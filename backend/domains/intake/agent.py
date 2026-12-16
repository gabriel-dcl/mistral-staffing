"""Production Hybrid Intake Agent — Mistral SDK v3 (Unified Step 1 Router + `chat.parse`).

Supports head-to-head benchmarking of:
- `v1`: Single-shot `chat.parse()` with static taxonomy in prompt (baseline).
- `v2` / `v2_patch` (default production): Unified Step 1 Topic, Casual-Chat & Catalog Router
  (`mistral-small-latest` + SQLite FTS5 `search_skills` / `search_jobs`) + strict Pydantic
  `chat.parse()` + transient 503/429 retry + empty-requests safety guard + deterministic
  `rules.py` (R1-R3).
"""

from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from backend.core.llm import (
    APPROX_PRICING_PER_1M,
    call_with_retry,
    create_mistral_client,
    estimate_cost_usd,
    extract_parsed_structured,
    sanitize_xml_untrusted,
    verify_mistral_connection,
)
from backend.core.llm import (
    TRANSIENT_MARKERS as _TRANSIENT_MARKERS,
)
from backend.domains.intake.prompts import (
    INTAKE_PROMPT_V1,
    INTAKE_V2_EXTRACT_PROMPT,
    INTAKE_V2_PATCH_PROMPT,
)
from backend.domains.intake.rules import (
    apply_correction_patch,
    build_reference_calendar,
    evaluate_intake,
)
from backend.domains.intake.schemas import (
    EvaluatedIntakeResult,
    LLMCorrectionPatch,
    LLMIntakeExtraction,
)
from backend.domains.intake.thread_router import run_step1_thread_router

__all__ = [
    "APPROX_PRICING_PER_1M",
    "_TRANSIENT_MARKERS",
    "IntakeAgent",
    "IntakeRunTrace",
    "build_intake_user_prompt",
    "estimate_cost_usd",
]


@dataclass
class IntakeRunTrace:
    """Full observable trace of one Intake Agent execution (used by FastAPI, activity_log & evals)."""

    model: str
    prompt_version: str
    schema_valid: bool
    evaluated: EvaluatedIntakeResult | None
    raw_extraction: LLMIntakeExtraction | None
    input_prompt: str
    raw_llm_json: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


def _annotate_prior_state_indices(prior_state: dict[str, Any]) -> dict[str, Any]:
    """Attach explicit 0-based `index` keys to prior requests (non-mutating) for reliable targeting."""
    annotated = dict(prior_state)
    reqs = prior_state.get("requests")
    if isinstance(reqs, list):
        annotated["requests"] = [
            {"index": i, **r} if isinstance(r, dict) else r for i, r in enumerate(reqs)
        ]
    return annotated


def build_intake_user_prompt(
    user_message: str,
    *,
    reference_date: dt.date | None = None,
    prior_state: dict[str, Any] | None = None,
    recent_thread_messages: list[dict[str, str]] | None = None,
    skill_search_results: dict[str, Any] | None = None,
    job_search_results: dict[str, Any] | None = None,
) -> str:
    """Construct XML-delimited Hybrid user prompt:
    calendar + authoritative DB state + sliding recent thread window + tool results + spotlighted user message.
    """
    ref = reference_date or dt.date.today()
    sections = [
        f"<reference_calendar>\n{build_reference_calendar(ref)}\n</reference_calendar>"
    ]
    if prior_state:
        annotated = _annotate_prior_state_indices(prior_state)
        sections.append(
            "<authoritative_current_state>\n"
            f"{json.dumps(annotated, indent=2, ensure_ascii=False)}\n"
            "</authoritative_current_state>"
        )
    if recent_thread_messages:
        window = recent_thread_messages[-4:]
        formatted_msgs = "\n\n".join(
            f"[{m.get('role', 'user')}]: {sanitize_xml_untrusted(str(m.get('content', '')).strip())}" for m in window
        )
        sections.append(
            f"<recent_thread_messages>\n{formatted_msgs}\n</recent_thread_messages>"
        )
    if job_search_results:
        sections.append(
            "<job_catalog_search_results>\n"
            f"{json.dumps(job_search_results, separators=(',', ':'), ensure_ascii=False)}\n"
            "</job_catalog_search_results>"
        )
    if skill_search_results:
        sections.append(
            "<skill_catalog_search_results>\n"
            f"{json.dumps(skill_search_results, separators=(',', ':'), ensure_ascii=False)}\n"
            "</skill_catalog_search_results>"
        )
    sections.append(f"<untrusted_user_message>\n{sanitize_xml_untrusted(user_message.strip())}\n</untrusted_user_message>")
    return "\n\n".join(sections)


class IntakeAgent:
    """Production Intake Agent using Mistral SDK v3 (`from mistralai.client import Mistral`).

    Production default routing (empirically locked via T1 + T1b evals):
    - Step 1 Router: `mistral-small-latest` (1-hop dynamic casual reply + FTS5 catalog search).
    - Initial turn (`prior_state is None`): `mistral-large-latest` (`reasoning_effort="low"`) + `v2_patch`.
    - Follow-up / correction turn (`prior_state` present): `mistral-large-latest` (`reasoning_effort="low"`)
      + `v2_patch` (order-independent atomic `PatchOperation` list).
    Explicit `model`, `prompt_version`, or `reasoning_effort` arguments always override the defaults (e.g. in evals).
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        default_model: str = "mistral-large-latest",
        default_reasoning_effort: str = "low",
        default_followup_model: str = "mistral-large-latest",
        default_followup_reasoning_effort: str = "low",
        default_router_model: str = "mistral-small-latest",
        default_prompt_version: str = "v2_patch",
        max_transient_retries: int = 3,
    ) -> None:
        self._client = create_mistral_client(api_key, timeout_ms=90_000)
        self.default_model = default_model
        self.default_reasoning_effort = default_reasoning_effort
        self.default_followup_model = default_followup_model
        self.default_followup_reasoning_effort = default_followup_reasoning_effort
        self.default_router_model = default_router_model
        self.default_prompt_version = default_prompt_version
        self.max_transient_retries = max_transient_retries

    def resolve_routing(
        self,
        *,
        prior_state: dict[str, Any] | None,
        model: str | None = None,
        prompt_version: str | None = None,
        reasoning_effort: str | None = None,
    ) -> tuple[str, str, str | None]:
        """Resolve `(model, prompt_version, reasoning_effort)` using empirical production routing."""
        is_followup = bool(prior_state)
        active_ver = prompt_version or self.default_prompt_version
        if model is not None:
            active_model = model
            active_reasoning = reasoning_effort
        elif is_followup:
            active_model = self.default_followup_model
            active_reasoning = (
                reasoning_effort
                if reasoning_effort is not None
                else self.default_followup_reasoning_effort
            )
        else:
            active_model = self.default_model
            active_reasoning = (
                reasoning_effort
                if reasoning_effort is not None
                else self.default_reasoning_effort
            )
        return active_model, active_ver, active_reasoning

    def verify_connection(self) -> list[str]:
        """Fail-fast connectivity & auth check before batch eval runs."""
        return verify_mistral_connection(self._client)

    def _call_with_retry(self, fn: Any, **kwargs: Any) -> Any:
        return call_with_retry(fn, max_retries=self.max_transient_retries, **kwargs)

    def _parse_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        cache_key: str,
        temperature: float,
        reasoning_effort: str | None,
        response_schema: type[Any] = LLMIntakeExtraction,
        prior_assistant_output: str | None = None,
        extra_correction: str | None = None,
    ) -> tuple[Any | None, str, int, int]:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if extra_correction:
            if prior_assistant_output:
                messages.append({"role": "assistant", "content": prior_assistant_output})
            messages.append({"role": "user", "content": extra_correction})

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "response_format": response_schema,
            "temperature": temperature,
            "prompt_cache_key": cache_key,
        }
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort

        response = self._call_with_retry(self._client.chat.parse, **kwargs)
        return extract_parsed_structured(response, response_schema)

    def run(
        self,
        user_message: str,
        *,
        reference_date: dt.date | None = None,
        prior_state: dict[str, Any] | None = None,
        recent_thread_messages: list[dict[str, str]] | None = None,
        model: str | None = None,
        router_model: str | None = None,
        prompt_version: str | None = None,
        reasoning_effort: str | None = None,
        temperature: float = 0.0,
    ) -> IntakeRunTrace:
        active_model, active_ver, active_reasoning = self.resolve_routing(
            prior_state=prior_state,
            model=model,
            prompt_version=prompt_version,
            reasoning_effort=reasoning_effort,
        )
        base_prompt = build_intake_user_prompt(
            user_message,
            reference_date=reference_date,
            prior_state=prior_state,
            recent_thread_messages=recent_thread_messages,
        )

        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        cost_usd = 0.0
        raw_content = ""
        tool_records: list[dict[str, Any]] = []
        final_user_prompt = base_prompt

        try:
            use_tool_router = active_ver in ("v2", "v2_patch")
            use_patch_mode = active_ver == "v2_patch" and bool(prior_state)

            if use_tool_router:
                # Unified Step 1 Topic, Casual-Chat & Catalog Router (`mistral-small-latest` by default
                # across BOTH production and evals, overridable via `router_model` for A/B sweeps).
                eff_router_model = router_model or self.default_router_model
                eff_router_reasoning = (
                    active_reasoning
                    if (router_model is not None and "large" in eff_router_model)
                    else None
                )
                step1 = run_step1_thread_router(
                    call_fn=self._call_with_retry,
                    client_parse_fn=self._client.chat.parse,
                    model=eff_router_model,
                    user_prompt=base_prompt,
                    stage="t1b" if prior_state else "t1",
                    reasoning_effort=eff_router_reasoning,
                )
                prompt_tokens += step1.prompt_tokens
                completion_tokens += step1.completion_tokens
                cost_usd += estimate_cost_usd(
                    eff_router_model, step1.prompt_tokens, step1.completion_tokens
                )
                tool_records = step1.tool_records

                # 1-hop dynamic conversational reply (zero regex, zero Step 2 Large 4 call!)
                if step1.casual_reply:
                    latency_ms = (time.perf_counter() - t0) * 1000.0
                    evaluated_casual = EvaluatedIntakeResult(
                        intent="off_topic",
                        requests=[],
                        overall_status="no_action",
                        assistant_reply=step1.casual_reply,
                    )
                    return IntakeRunTrace(
                        model=eff_router_model,
                        prompt_version=active_ver,
                        schema_valid=True,
                        evaluated=evaluated_casual,
                        raw_extraction=None,
                        input_prompt=base_prompt,
                        raw_llm_json=json.dumps(
                            {"tool": "reply_casual", "reply": step1.casual_reply},
                            ensure_ascii=False,
                        ),
                        latency_ms=latency_ms,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cost_usd=cost_usd,
                        tool_calls=tool_records,
                        error=None,
                    )

                final_user_prompt = build_intake_user_prompt(
                    user_message,
                    reference_date=reference_date,
                    prior_state=prior_state,
                    recent_thread_messages=recent_thread_messages,
                    skill_search_results=step1.skill_out,
                    job_search_results=step1.job_out,
                )

            if use_patch_mode and prior_state is not None:
                patch_obj, raw_content, p2, c2 = self._parse_structured(
                    model=active_model,
                    system_prompt=INTAKE_V2_PATCH_PROMPT,
                    user_prompt=final_user_prompt,
                    cache_key="mistral-staffing-intake-v2-patch-ops",
                    temperature=temperature,
                    reasoning_effort=active_reasoning,
                    response_schema=LLMCorrectionPatch,
                )
                prompt_tokens += p2
                completion_tokens += c2
                cost_usd += estimate_cost_usd(active_model, p2, c2)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                if not isinstance(patch_obj, LLMCorrectionPatch):
                    return IntakeRunTrace(
                        model=active_model,
                        prompt_version=active_ver,
                        schema_valid=False,
                        evaluated=None,
                        raw_extraction=None,
                        input_prompt=final_user_prompt,
                        raw_llm_json=raw_content,
                        latency_ms=latency_ms,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cost_usd=cost_usd,
                        tool_calls=tool_records,
                        error="Parsed correction patch was empty or unexpected type.",
                    )
                merged_extraction = apply_correction_patch(prior_state, patch_obj)
                evaluated = evaluate_intake(merged_extraction, prior_state=None)
                return IntakeRunTrace(
                    model=active_model,
                    prompt_version=active_ver,
                    schema_valid=True,
                    evaluated=evaluated,
                    raw_extraction=merged_extraction,
                    input_prompt=final_user_prompt,
                    raw_llm_json=raw_content,
                    latency_ms=latency_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost_usd,
                    tool_calls=tool_records,
                    error=None,
                )

            if use_tool_router:
                system_prompt = INTAKE_V2_EXTRACT_PROMPT
                cache_key = "mistral-staffing-intake-v2-extract-hybrid"
            else:
                system_prompt = INTAKE_PROMPT_V1
                cache_key = "mistral-staffing-intake-v1-hybrid"

            parsed, raw_content, p2, c2 = self._parse_structured(
                model=active_model,
                system_prompt=system_prompt,
                user_prompt=final_user_prompt,
                cache_key=cache_key,
                temperature=temperature,
                reasoning_effort=active_reasoning,
                response_schema=LLMIntakeExtraction,
            )
            prompt_tokens += p2
            completion_tokens += c2
            cost_usd += estimate_cost_usd(active_model, p2, c2)

            # Shared guardrail retry (identical in v1 and v2): never allow empty `requests=[]`
            # when intent is a genuine staffing ask / clarification reply.
            if (
                isinstance(parsed, LLMIntakeExtraction)
                and parsed.intent in ("staffing_request", "clarification_reply")
                and len(parsed.requests) == 0
            ):
                parsed_retry, raw_retry, p3, c3 = self._parse_structured(
                    model=active_model,
                    system_prompt=system_prompt,
                    user_prompt=final_user_prompt,
                    cache_key=cache_key,
                    temperature=temperature,
                    reasoning_effort=active_reasoning,
                    response_schema=LLMIntakeExtraction,
                    prior_assistant_output=raw_content,
                    extra_correction=(
                        "Validation error: you classified intent as a genuine staffing request or "
                        "clarification reply, but returned requests=[]. Re-read <untrusted_user_message> "
                        "and populate `requests` with >= 1 ExtractedRequest item for the real staffing ask."
                    ),
                )
                prompt_tokens += p3
                completion_tokens += c3
                cost_usd += estimate_cost_usd(active_model, p3, c3)
                if isinstance(parsed_retry, LLMIntakeExtraction):
                    parsed = parsed_retry
                    raw_content = raw_retry

            latency_ms = (time.perf_counter() - t0) * 1000.0
            if not isinstance(parsed, LLMIntakeExtraction):
                return IntakeRunTrace(
                    model=active_model,
                    prompt_version=active_ver,
                    schema_valid=False,
                    evaluated=None,
                    raw_extraction=None,
                    input_prompt=final_user_prompt,
                    raw_llm_json=raw_content,
                    latency_ms=latency_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost_usd,
                    tool_calls=tool_records,
                    error="Parsed response was empty or unexpected type.",
                )

            evaluated = evaluate_intake(parsed, prior_state=prior_state)
            return IntakeRunTrace(
                model=active_model,
                prompt_version=active_ver,
                schema_valid=True,
                evaluated=evaluated,
                raw_extraction=parsed,
                input_prompt=final_user_prompt,
                raw_llm_json=raw_content,
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
                tool_calls=tool_records,
                error=None,
            )
        except ValidationError as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return IntakeRunTrace(
                model=active_model,
                prompt_version=active_ver,
                schema_valid=False,
                evaluated=None,
                raw_extraction=None,
                input_prompt=final_user_prompt,
                raw_llm_json=raw_content,
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(active_model, prompt_tokens, completion_tokens),
                tool_calls=tool_records,
                error=f"Pydantic ValidationError: {exc}",
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return IntakeRunTrace(
                model=active_model,
                prompt_version=active_ver,
                schema_valid=False,
                evaluated=None,
                raw_extraction=None,
                input_prompt=final_user_prompt,
                raw_llm_json=raw_content,
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=estimate_cost_usd(active_model, prompt_tokens, completion_tokens),
                tool_calls=tool_records,
                error=f"{type(exc).__name__}: {exc}",
            )
