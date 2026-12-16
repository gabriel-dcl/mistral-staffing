"""Shared Mistral AI SDK v3 client factory, transient retry helper, and cost observability."""

from __future__ import annotations

import time
from collections.abc import Callable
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
}

TRANSIENT_MARKERS: tuple[str, ...] = (
    "Status 429",
    "Status 503",
    "Status 502",
    "Status 504",
    "high load",
)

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


def create_mistral_client(api_key: str | None = None, *, timeout_ms: int = 90_000) -> Mistral:
    """Instantiate a configured Mistral SDK v3 client."""
    return Mistral(api_key=resolve_mistral_api_key(api_key), timeout_ms=timeout_ms)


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
            msg = str(exc)
            if attempt < max_retries and any(marker in msg for marker in TRANSIENT_MARKERS):
                time.sleep(1.5 * (2**attempt))
                continue
            raise
    raise last_exc  # type: ignore[misc]


def extract_parsed_structured(
    response: Any,
    schema: type[ModelT],
) -> tuple[ModelT | None, str, int, int]:
    """Extract `(parsed_model, raw_content, prompt_tokens, completion_tokens)` from `chat.parse()`."""
    p_tok = response.usage.prompt_tokens or 0 if response.usage else 0
    c_tok = response.usage.completion_tokens or 0 if response.usage else 0
    msg = response.choices[0].message
    raw_content = msg.content if isinstance(msg.content, str) else str(msg.content or "")
    parsed = getattr(msg, "parsed", None)
    if parsed is None and raw_content:
        parsed = schema.model_validate_json(raw_content)
    return (parsed if isinstance(parsed, schema) else None), raw_content, p_tok, c_tok
