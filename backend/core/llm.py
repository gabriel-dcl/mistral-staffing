"""Shared Mistral AI SDK v3 client factory, transient retry helper, and cost observability."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, TypeVar

from mistralai.client import Mistral
from pydantic import BaseModel

from backend.core.config import get_settings

MISTRAL_KEY_PLACEHOLDER = "your_mistral_api_key_here"

# Approximate USD per 1M tokens (input, output) for cost observability in evals & logs.
APPROX_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "ministral-3b-latest": (0.04, 0.04),
    "ministral-8b-latest": (0.10, 0.10),
    "ministral-14b-latest": (0.20, 0.20),
    "mistral-small-latest": (0.15, 0.45),
    "mistral-medium-latest": (0.40, 2.00),
    "mistral-large-latest": (2.00, 6.00),
    "mistral-5-flash": (0.21, 0.60),
    "mistral-5-0-flash": (0.21, 0.60),
    "mistral-5-nano": (0.105, 0.30),
    "mistral-5-0-nano": (0.105, 0.30),
}


def supports_explicit_temperature(model: str) -> bool:
    """Mistral 5 reasoning models control temperature via `reasoning_effort` and reject explicit `temperature != 1.0`."""
    return not model.lower().startswith("mistral-5-")


def get_default_domain_model() -> str:
    """Return the configured default domain model (`MISTRAL_DOMAIN_MODEL`, default `mistral-5-flash`)."""
    return (get_settings().mistral_domain_model or "mistral-5-flash").strip() or "mistral-5-flash"

TRANSIENT_MARKERS: tuple[str, ...] = (
    "Status 429",
    "Status 503",
    "Status 502",
    "Status 504",
    "high load",
    "ReadTimeout",
    "TimeoutException",
    "ConnectTimeout",
    "timed out",
    "RemoteProtocolError",
)


_UNTRUSTED_CLOSING_TAG_RE = re.compile(
    r"</\s*(untrusted_[a-z0-9_]*|latest_user_[a-z0-9_]*|recent_thread(?:_messages)?|cloisonned_context|authoritative_current_state|active_staffing_plan|verified_state)\b",
    re.IGNORECASE,
)


def sanitize_xml_untrusted(text: str) -> str:
    """Escape closing XML tags (case-insensitively) for spotlighted prompt blocks to prevent delimiter breakout."""
    return _UNTRUSTED_CLOSING_TAG_RE.sub(lambda m: f"&lt;{m.group(0)[1:]}", text or "")

T = TypeVar("T")
ModelT = TypeVar("ModelT", bound=BaseModel)


def is_mistral_configured(api_key: str | None = None) -> bool:
    """Return True when a non-placeholder MISTRAL_API_KEY is available."""
    key = (api_key if api_key is not None else get_settings().mistral_api_key or "").strip()
    return bool(key and key != MISTRAL_KEY_PLACEHOLDER)


def resolve_mistral_api_key(api_key: str | None = None) -> str:
    """Return a validated Mistral API key or raise a clear configuration error."""
    key = (api_key or get_settings().mistral_api_key or "").strip()
    if not key or key == MISTRAL_KEY_PLACEHOLDER:
        raise RuntimeError(
            "MISTRAL_API_KEY is not configured. Copy .env.example to .env and set your Mistral API key."
        )
    return key


@lru_cache(maxsize=8)
def _cached_mistral_client(resolved_key: str, timeout_ms: int) -> Mistral:
    return Mistral(api_key=resolved_key, timeout_ms=timeout_ms)


def create_mistral_client(api_key: str | None = None, *, timeout_ms: int = 90_000) -> Mistral:
    """Return a pooled, configured Mistral SDK v3 client (reuses underlying httpx connection pool)."""
    return _cached_mistral_client(resolve_mistral_api_key(api_key), int(timeout_ms))


def verify_mistral_connection(client: Mistral) -> list[str]:
    """Fail-fast connectivity & auth check returning available model IDs."""
    return [m.id for m in client.models.list().data]


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = APPROX_PRICING_PER_1M.get(model, (0.50, 1.50))
    return (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0


def call_with_retry(
    fn: Callable[..., T],
    *,
    max_retries: int = 3,
    **kwargs: Any,
) -> T:
    """Execute a Mistral SDK call with exponential backoff on transient 429/5xx load errors."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return fn(**kwargs)
        except Exception as exc:
            last_exc = exc
            msg = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries and any(marker in msg for marker in TRANSIENT_MARKERS):
                time.sleep(1.5 * (2**attempt))
                continue
            raise
    raise last_exc  # type: ignore[misc]


def _extract_text_from_content(content: Any) -> str:
    """Safely extract text from Mistral v3 content (string OR list of TextChunk/ThinkChunk objects)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_parts: list[str] = []
        for chunk in content:
            ctype = getattr(chunk, "type", None) or (chunk.get("type") if isinstance(chunk, dict) else None)
            if ctype == "thinking":
                continue
            txt = getattr(chunk, "text", None) if not isinstance(chunk, dict) else chunk.get("text")
            if isinstance(txt, str) and txt:
                text_parts.append(txt)
        if text_parts:
            return "".join(text_parts)
    return str(content)


def extract_parsed_structured(
    response: Any,
    schema: type[ModelT],
) -> tuple[ModelT | None, str, int, int]:
    """Extract `(parsed_model, raw_content, prompt_tokens, completion_tokens)` from `chat.parse()`."""
    p_tok = response.usage.prompt_tokens or 0 if response.usage else 0
    c_tok = response.usage.completion_tokens or 0 if response.usage else 0
    msg = response.choices[0].message
    raw_content = _extract_text_from_content(msg.content)
    parsed = getattr(msg, "parsed", None)
    if parsed is None and raw_content:
        parsed = schema.model_validate_json(raw_content)
    return (parsed if isinstance(parsed, schema) else None), raw_content, p_tok, c_tok
