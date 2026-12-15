from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.agents.brief_agent import BriefAgent
from backend.agents.change_of_plan_agent import ChangeOfPlanAgent
from backend.agents.intake_agent import IntakeAgent
from backend.config import get_settings
from backend.schemas.briefs import BriefLanguage, BriefType, EvaluatedBriefResult
from backend.schemas.change_of_plan import EvaluatedChangeOfPlanResult
from backend.schemas.intake import EvaluatedIntakeResult, ThreadMessage

settings = get_settings()

app = FastAPI(
    title="Mistral Staffing API",
    version="0.1.0",
    description="AI-native staffing workflow engine backed by SQLite/FTS5 and Mistral AI.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class IntakeParseRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    reference_date: date | None = None
    prior_state: dict[str, Any] | None = None
    recent_thread_messages: list[ThreadMessage] | None = None
    model: str | None = None
    prompt_version: str | None = None


class IntakeParseResponse(BaseModel):
    result: EvaluatedIntakeResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class ChangeOfPlanRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    active_plan: dict[str, Any]
    reference_date: date | None = None
    recent_thread_messages: list[ThreadMessage] | None = None
    model: str | None = None
    prompt_version: str | None = None


class ChangeOfPlanResponse(BaseModel):
    result: EvaluatedChangeOfPlanResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class BriefGenerateRequest(BaseModel):
    brief_type: BriefType
    context: dict[str, Any]
    output_language: BriefLanguage = "en"
    model: str | None = None
    prompt_version: str | None = None


class BriefGenerateResponse(BaseModel):
    result: EvaluatedBriefResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "env": settings.app_env,
        "mistral_configured": bool(
            settings.mistral_api_key and settings.mistral_api_key != "your_mistral_api_key_here"
        ),
        "slack_enabled": settings.slack_enabled,
    }


@app.post("/api/intake/parse", response_model=IntakeParseResponse)
def parse_intake(payload: IntakeParseRequest) -> IntakeParseResponse:
    try:
        agent = IntakeAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        payload.message,
        reference_date=payload.reference_date,
        prior_state=payload.prior_state,
        recent_thread_messages=(
            [m.model_dump() for m in payload.recent_thread_messages]
            if payload.recent_thread_messages
            else None
        ),
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(status_code=502, detail=trace.error or "Intake extraction failed.")

    return IntakeParseResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


@app.post("/api/change-of-plan/parse", response_model=ChangeOfPlanResponse)
def parse_change_of_plan(payload: ChangeOfPlanRequest) -> ChangeOfPlanResponse:
    try:
        agent = ChangeOfPlanAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        payload.message,
        active_plan=payload.active_plan,
        reference_date=payload.reference_date,
        recent_thread_messages=(
            [m.model_dump() for m in payload.recent_thread_messages]
            if payload.recent_thread_messages
            else None
        ),
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(
            status_code=502, detail=trace.error or "Change-of-plan extraction failed."
        )

    return ChangeOfPlanResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


@app.post("/api/briefs/generate", response_model=BriefGenerateResponse)
def generate_brief(payload: BriefGenerateRequest) -> BriefGenerateResponse:
    try:
        agent = BriefAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        brief_type=payload.brief_type,
        context=payload.context,
        output_language=payload.output_language,
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(status_code=502, detail=trace.error or "Brief generation failed.")

    return BriefGenerateResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
