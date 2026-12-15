"""Unified Mistral API client wrapper for evals with latency, tokens, and cost tracking."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from dotenv import load_dotenv
from mistralai.client import Mistral
from pydantic import BaseModel, ValidationError

load_dotenv()

TModel = TypeVar("TModel", bound=BaseModel)

# Approximate USD per 1M tokens for benchmark cost comparison (input, output).
# Update if Mistral updates list pricing on console.mistral.ai.
APPROX_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "ministral-8b-latest": (0.10, 0.10),
    "ministral-14b-latest": (0.20, 0.20),
    "mistral-small-latest": (0.15, 0.45),
    "mistral-medium-latest": (0.40, 2.00),
    "mistral-large-latest": (2.00, 6.00),
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = APPROX_PRICING_PER_1M.get(model, (0.50, 1.50))
    return (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0


@dataclass
class StructuredCallResult:
    parsed: Any | None
    raw_content: str
    schema_valid: bool
    error: str | None
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


@dataclass
class TextCallResult:
    text: str
    error: str | None
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


@dataclass
class ToolCallRecord:
    name: str
    arguments: dict[str, Any]
    output: Any


@dataclass
class ToolLoopCallResult:
    final_text: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    turns: int = 0
    error: str | None = None
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


class MistralEvalClient:
    """Thin instrumented wrapper around Mistral's official Python SDK."""

    def __init__(self, api_key: str | None = None) -> None:
        resolved_key = api_key or os.getenv("MISTRAL_API_KEY", "").strip()
        if not resolved_key or resolved_key == "your_mistral_api_key_here":
            raise RuntimeError(
                "MISTRAL_API_KEY is not configured. Copy .env.example to .env and set your key, "
                "or run with --dry-run to validate datasets and harness offline."
            )
        self._client = Mistral(api_key=resolved_key)

    def call_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_message: str,
        response_model: type[TModel],
        temperature: float = 0.0,
    ) -> StructuredCallResult:
        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        raw_content = ""
        try:
            response = self._client.chat.parse(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                response_format=response_model,
                temperature=temperature,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            if response.usage:
                prompt_tokens = response.usage.prompt_tokens or 0
                completion_tokens = response.usage.completion_tokens or 0
            msg = response.choices[0].message
            raw_content = msg.content if isinstance(msg.content, str) else str(msg.content or "")
            parsed = getattr(msg, "parsed", None)
            if parsed is None and raw_content:
                parsed = response_model.model_validate_json(raw_content)
            return StructuredCallResult(
                parsed=parsed,
                raw_content=raw_content,
                schema_valid=parsed is not None,
                error=None if parsed is not None else "Empty parsed object",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
        except ValidationError as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return StructuredCallResult(
                parsed=None,
                raw_content=raw_content,
                schema_valid=False,
                error=f"Pydantic validation failed: {exc}",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return StructuredCallResult(
                parsed=None,
                raw_content=raw_content,
                schema_valid=False,
                error=f"{type(exc).__name__}: {exc}",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )

    def call_text(
        self,
        *,
        model: str,
        system_prompt: str,
        user_message: str,
        temperature: float = 0.2,
    ) -> TextCallResult:
        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        try:
            response = self._client.chat.complete(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=temperature,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            if response.usage:
                prompt_tokens = response.usage.prompt_tokens or 0
                completion_tokens = response.usage.completion_tokens or 0
            content = response.choices[0].message.content
            text = content if isinstance(content, str) else str(content or "")
            return TextCallResult(
                text=text,
                error=None,
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return TextCallResult(
                text="",
                error=f"{type(exc).__name__}: {exc}",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )

    def call_with_tools(
        self,
        *,
        model: str,
        system_prompt: str,
        user_message: str,
        tools: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], Any],
        max_turns: int = 4,
        temperature: float = 0.0,
    ) -> ToolLoopCallResult:
        t0 = time.perf_counter()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]
        tool_records: list[ToolCallRecord] = []
        prompt_tokens = 0
        completion_tokens = 0
        final_text = ""

        try:
            for turn in range(1, max_turns + 1):
                response = self._client.chat.complete(
                    model=model,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    temperature=temperature,
                )
                if response.usage:
                    prompt_tokens += response.usage.prompt_tokens or 0
                    completion_tokens += response.usage.completion_tokens or 0

                msg = response.choices[0].message
                tool_calls = getattr(msg, "tool_calls", None) or []

                if not tool_calls:
                    content = msg.content
                    final_text = content if isinstance(content, str) else str(content or "")
                    latency_ms = (time.perf_counter() - t0) * 1000.0
                    return ToolLoopCallResult(
                        final_text=final_text,
                        tool_calls=tool_records,
                        turns=turn,
                        error=None,
                        latency_ms=latency_ms,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
                    )

                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in tool_calls
                    ],
                }
                messages.append(assistant_msg)

                for tc in tool_calls:
                    raw_args = tc.function.arguments
                    args = (
                        json.loads(raw_args)
                        if isinstance(raw_args, str) and raw_args.strip()
                        else (raw_args if isinstance(raw_args, dict) else {})
                    )
                    output = tool_executor(tc.function.name, args)
                    tool_records.append(
                        ToolCallRecord(name=tc.function.name, arguments=args, output=output)
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "name": tc.function.name,
                            "tool_call_id": tc.id,
                            "content": json.dumps(output, ensure_ascii=False),
                        }
                    )

            latency_ms = (time.perf_counter() - t0) * 1000.0
            return ToolLoopCallResult(
                final_text=final_text,
                tool_calls=tool_records,
                turns=max_turns,
                error="Exceeded max_turns without producing a final answer",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return ToolLoopCallResult(
                final_text=final_text,
                tool_calls=tool_records,
                turns=len(tool_records),
                error=f"{type(exc).__name__}: {exc}",
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
