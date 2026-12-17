"""Shared Step 1 Unified Topic, Casual-Chat & Catalog Router (T1, T1b, and T2).

Uses Mistral Structured Outputs (`chat.parse(RouterDecision)`) with an explicit mutually exclusive
`route` enum (`staffing_pass_through` | `staffing_catalog_search` | `pure_casual_chat`), eliminating
the tool-calling bias where `chat.complete` called `reply_casual()` instead of emitting `SKIP_TOOLS`:
1. `pure_casual_chat`: Warm, dynamic 1-hop LLM reply for pure social greetings/small talk/praise
   (~0.45s, 0 regex, 0 Step 2 `Large 4` call, 0 DB write).
2. `staffing_catalog_search`: Parallel SQLite FTS5 `execute_search_jobs()` + `execute_search_skills()`
   injected into Step 2 (`T1`, `T1b`, AND `T2 change_skills` -> 0 orphan slugs!).
3. `staffing_pass_through`: Explicit first-class pass-through to Step 2 (`Large 4`) for pure
   date/city/FTE/swap/Q&A/KPI/safety turns.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.core.llm import supports_explicit_temperature
from backend.domains.intake.prompts import THREAD_ROUTER_PROMPT
from backend.domains.intake.skill_search import (
    execute_search_jobs,
    execute_search_skills,
)

RouterRoute = Literal[
    "staffing_pass_through",
    "staffing_catalog_search",
    "pure_casual_chat",
]


class RouterDecision(BaseModel):
    """Explicit 3-way structured routing decision emitted by Step 1 (`mistral-small-latest`)."""

    route: RouterRoute = Field(
        description=(
            "Choose ONE mutually exclusive route FIRST: "
            "'staffing_pass_through' (DEFAULT for edits/clarifications/swaps/dates/cities/short answers/Q&A/KPI/safety without new skills), "
            "'staffing_catalog_search' (any new role/skill/workshop/industry needing SQLite FTS5 lookup), or "
            "'pure_casual_chat' (ONLY 100% pure social greeting/shoutout/thanks/wrong-window banter with ZERO business action or question)."
        )
    )
    job_queries: list[str] = Field(
        default_factory=list,
        description="Job titles/acronyms for FTS5 search_jobs (ONLY when route='staffing_catalog_search').",
    )
    skill_queries: list[str] = Field(
        default_factory=list,
        description="Concise ENGLISH technical skills, specialties inside job titles, and client industry domains for FTS5 search_skills (ONLY when route='staffing_catalog_search').",
    )
    casual_reply: str | None = Field(
        default=None,
        description="Warm 1-2 sentence colleague reply in the user's exact language ONLY when route='pure_casual_chat'; MUST be null otherwise.",
    )


@dataclass
class ThreadRouteOutcome:
    """Observable result of Step 1 unified routing."""

    router_model: str
    route: RouterRoute = "staffing_pass_through"
    casual_reply: str | None = None
    skill_out: dict[str, Any] | None = None
    job_out: dict[str, Any] | None = None
    tool_records: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


def route_thread_message(
    *,
    call_fn: Callable[..., Any],
    client_parse_fn: Callable[..., Any],
    model: str,
    user_prompt: str,
    stage: str,  # "t1" | "t1b" | "t2"
    reasoning_effort: str | None = None,
) -> ThreadRouteOutcome:
    """Run the unified Step 1 LLM router via `chat.parse(RouterDecision)`."""
    cache_key = f"mistral-staffing-step1-router-parse-{stage}"
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": THREAD_ROUTER_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": RouterDecision,
        "prompt_cache_key": cache_key,
    }
    if supports_explicit_temperature(model):
        kwargs["temperature"] = 0.0
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort

    resp = call_fn(client_parse_fn, **kwargs)
    p_tok = resp.usage.prompt_tokens or 0 if resp.usage else 0
    c_tok = resp.usage.completion_tokens or 0 if resp.usage else 0

    msg = resp.choices[0].message
    parsed = getattr(msg, "parsed", None)
    if parsed is None:
        raw_content = msg.content if isinstance(msg.content, str) else str(msg.content or "")
        if raw_content.strip():
            parsed = RouterDecision.model_validate_json(raw_content)

    if not isinstance(parsed, RouterDecision):
        return ThreadRouteOutcome(
            router_model=model,
            route="staffing_pass_through",
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
        )

    skill_queries = [str(q).strip() for q in (parsed.skill_queries or []) if str(q).strip()]
    job_queries = [str(q).strip() for q in (parsed.job_queries or []) if str(q).strip()]
    casual_reply = (parsed.casual_reply or "").strip() or None

    if parsed.route == "pure_casual_chat" and casual_reply and not skill_queries and not job_queries:
        return ThreadRouteOutcome(
            router_model=model,
            route="pure_casual_chat",
            casual_reply=casual_reply,
            tool_records=[{"route": "pure_casual_chat", "reply_preview": casual_reply[:120]}],
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
        )

    records: list[dict[str, Any]] = []
    skill_out: dict[str, Any] | None = None
    job_out: dict[str, Any] | None = None

    if parsed.route == "staffing_catalog_search" or skill_queries or job_queries:
        if skill_queries:
            skill_out = execute_search_skills(skill_queries, top_k_per_query=6)
            records.append(
                {
                    "tool": "search_skills",
                    "queries": skill_queries,
                    "candidate_count": len(skill_out["unique_canonical_candidates"]),
                    "candidate_slugs": [c["slug"] for c in skill_out["unique_canonical_candidates"]],
                }
            )
        if job_queries:
            job_out = execute_search_jobs(job_queries, top_k_per_query=3)
            records.append(
                {
                    "tool": "search_jobs",
                    "queries": job_queries,
                    "candidate_count": len(job_out["unique_job_profiles"]),
                    "job_slugs": [j["slug"] for j in job_out["unique_job_profiles"]],
                }
            )
        return ThreadRouteOutcome(
            router_model=model,
            route="staffing_catalog_search",
            skill_out=skill_out,
            job_out=job_out,
            tool_records=records,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
        )

    return ThreadRouteOutcome(
        router_model=model,
        route="staffing_pass_through",
        tool_records=[{"route": "staffing_pass_through"}],
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
    )
