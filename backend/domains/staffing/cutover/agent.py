"""Production Change-of-Plan Agent (T2) — Post-Staffing Change Diff & R7 Cutover Extraction.

Uses Mistral SDK v3 (`chat.parse` with FSM-proof order-independent `ActionParam` list)
paired with our deterministic `backend.domains.staffing.cutover.rules.evaluate_change_of_plan()` engine.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from backend.core.llm import (
    call_with_retry,
    create_mistral_client,
    estimate_cost_usd,
    extract_parsed_structured,
    get_default_domain_model,
    sanitize_xml_untrusted,
    supports_explicit_temperature,
    verify_mistral_connection,
)
from backend.domains.intake.rules import build_reference_calendar
from backend.domains.intake.thread_router import route_thread_message
from backend.domains.staffing.cutover.prompts import (
    CHANGE_OF_PLAN_PROMPT_V1,
    CHANGE_OF_PLAN_PROMPTS,
)
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    EvaluatedChangeOfPlanResult,
    LLMChangeOfPlanExtraction,
)


@dataclass
class ChangeOfPlanRunTrace:
    """Full observable trace of one T2 Change-of-Plan Agent execution."""

    model: str
    prompt_version: str
    schema_valid: bool
    evaluated: EvaluatedChangeOfPlanResult | None
    raw_extraction: LLMChangeOfPlanExtraction | None
    input_prompt: str
    raw_llm_json: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


def build_change_of_plan_user_prompt(
    user_message: str,
    *,
    active_plan: dict[str, Any],
    reference_date: dt.date | None = None,
    recent_thread_messages: list[dict[str, str]] | None = None,
    skill_search_results: dict[str, Any] | None = None,
    job_search_results: dict[str, Any] | None = None,
) -> str:
    """Construct XML-delimited user prompt combining calendar, active plan, catalog hits & spotlighted input."""
    ref = reference_date or dt.date.today()
    sections = [
        f"<reference_calendar>\n{build_reference_calendar(ref)}\n</reference_calendar>",
        f"<active_staffing_plan>\n{json.dumps(active_plan, indent=2, ensure_ascii=False)}\n</active_staffing_plan>",
    ]
    if recent_thread_messages:
        window = recent_thread_messages[-4:]
        formatted = "\n\n".join(
            f"[{m.get('role', 'user')}]: {sanitize_xml_untrusted(str(m.get('content', '')).strip())}" for m in window
        )
        sections.append(f"<recent_thread_messages>\n{formatted}\n</recent_thread_messages>")
    if job_search_results is not None:
        sections.append(
            f"<job_catalog_search_results>\n{json.dumps(job_search_results, separators=(',', ':'), ensure_ascii=False)}\n</job_catalog_search_results>"
        )
    if skill_search_results is not None:
        sections.append(
            f"<skill_catalog_search_results>\n{json.dumps(skill_search_results, separators=(',', ':'), ensure_ascii=False)}\n</skill_catalog_search_results>"
        )
    sections.append(f"<untrusted_user_message>\n{sanitize_xml_untrusted(user_message.strip())}\n</untrusted_user_message>")
    return "\n\n".join(sections)


class ChangeOfPlanAgent:
    """Production T2 Change-of-Plan Agent using Mistral SDK v3 (Unified Step 1 Router + `chat.parse` + R7 cutover).

    Empirically selected default (see `docs/eval-decisions.md`):
    - Step 1: Unified Topic, Casual-Chat & Catalog Router (`mistral-small-latest`) -> 1-hop dynamic
      `reply_casual()` on pure social chatter + SQLite FTS5 `search_skills`/`search_jobs` on `change_skills`
      (0 orphan slugs!).
    - Step 2: `mistral-5-flash` (`reasoning_effort="low"`, overridable via `MISTRAL_DOMAIN_MODEL`) + FSM-proof `ActionParam` schema.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        default_model: str | None = None,
        default_router_model: str = "mistral-small-latest",
        default_prompt_version: str = "v1",
        default_reasoning_effort: str | None = "low",
        max_transient_retries: int = 3,
    ) -> None:
        self._client = create_mistral_client(api_key, timeout_ms=90_000)
        self.default_model = default_model or get_default_domain_model()
        self.default_router_model = default_router_model
        self.default_prompt_version = default_prompt_version
        self.default_reasoning_effort = default_reasoning_effort
        self.max_transient_retries = max_transient_retries

    def verify_connection(self) -> list[str]:
        return verify_mistral_connection(self._client)

    def _call_with_retry(self, fn: Any, **kwargs: Any) -> Any:
        return call_with_retry(fn, max_retries=self.max_transient_retries, **kwargs)

    def run(
        self,
        user_message: str,
        *,
        active_plan: dict[str, Any],
        reference_date: dt.date | None = None,
        recent_thread_messages: list[dict[str, str]] | None = None,
        model: str | None = None,
        router_model: str | None = None,
        prompt_version: str | None = None,
        reasoning_effort: str | None = None,
        temperature: float = 0.0,
    ) -> ChangeOfPlanRunTrace:
        ref = reference_date or dt.date.today()
        active_model = model or self.default_model
        active_ver = prompt_version or self.default_prompt_version
        active_reasoning = (
            reasoning_effort
            if reasoning_effort is not None
            else (self.default_reasoning_effort if model is None else None)
        )
        system_prompt = CHANGE_OF_PLAN_PROMPTS.get(active_ver, CHANGE_OF_PLAN_PROMPT_V1)
        base_prompt = build_change_of_plan_user_prompt(
            user_message,
            active_plan=active_plan,
            reference_date=ref,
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
            # Unified Step 1 Topic, Casual-Chat & Catalog Router (`mistral-small-latest` by default)
            eff_router_model = router_model or self.default_router_model
            eff_router_reasoning = (
                active_reasoning
                if (
                    router_model is not None
                    and ("large" in eff_router_model or eff_router_model.lower().startswith("mistral-5-"))
                )
                else None
            )
            routing = route_thread_message(
                call_fn=self._call_with_retry,
                client_parse_fn=self._client.chat.parse,
                model=eff_router_model,
                user_prompt=base_prompt,
                stage="t2",
                reasoning_effort=eff_router_reasoning,
            )
            prompt_tokens += routing.prompt_tokens
            completion_tokens += routing.completion_tokens
            cost_usd += estimate_cost_usd(
                eff_router_model, routing.prompt_tokens, routing.completion_tokens
            )
            tool_records = routing.tool_records

            if routing.casual_reply:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                evaluated_casual = EvaluatedChangeOfPlanResult(
                    intent="off_topic",
                    project_id=active_plan.get("project_id"),
                    customer_name=active_plan.get("customer_name"),
                    actions=[],
                    timing_regime="no_action",
                    overall_status="no_action",
                    assistant_reply=routing.casual_reply,
                )
                return ChangeOfPlanRunTrace(
                    model=eff_router_model,
                    prompt_version=active_ver,
                    schema_valid=True,
                    evaluated=evaluated_casual,
                    raw_extraction=None,
                    input_prompt=base_prompt,
                    raw_llm_json=json.dumps(
                        {"tool": "reply_casual", "reply": routing.casual_reply},
                        ensure_ascii=False,
                    ),
                    latency_ms=latency_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost_usd,
                    tool_calls=tool_records,
                    error=None,
                )

            if routing.skill_out is not None or routing.job_out is not None:
                final_user_prompt = build_change_of_plan_user_prompt(
                    user_message,
                    active_plan=active_plan,
                    reference_date=ref,
                    recent_thread_messages=recent_thread_messages,
                    skill_search_results=routing.skill_out,
                    job_search_results=routing.job_out,
                )

            kwargs: dict[str, Any] = {
                "model": active_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": final_user_prompt},
                ],
                "response_format": LLMChangeOfPlanExtraction,
                "prompt_cache_key": f"mistral-staffing-t2-change-{active_ver}",
            }
            if supports_explicit_temperature(active_model):
                kwargs["temperature"] = temperature
            if active_reasoning is not None:
                kwargs["reasoning_effort"] = active_reasoning

            response = self._call_with_retry(self._client.chat.parse, **kwargs)
            parsed, raw_content, p2, c2 = extract_parsed_structured(response, LLMChangeOfPlanExtraction)
            prompt_tokens += p2
            completion_tokens += c2
            cost_usd += estimate_cost_usd(active_model, p2, c2)

            latency_ms = (time.perf_counter() - t0) * 1000.0
            if not isinstance(parsed, LLMChangeOfPlanExtraction):
                return ChangeOfPlanRunTrace(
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
                    error="Parsed ChangeOfPlan response was empty or unexpected type.",
                )

            evaluated = evaluate_change_of_plan(
                parsed, active_plan=active_plan, reference_date=ref
            )
            return ChangeOfPlanRunTrace(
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
        except (ValidationError, Exception) as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return ChangeOfPlanRunTrace(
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
                error=f"{type(exc).__name__}: {exc}",
            )
