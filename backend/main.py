"""Mistral Staffing FastAPI Application — Pragmatic Domain Slices Entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.core.config import get_settings
from backend.core.db import connect
from backend.core.llm import is_mistral_configured
from backend.core.seed import ensure_db_seeded, get_db_stats
from backend.domains.analytics.router import router as analytics_router
from backend.domains.briefs.router import router as briefs_router
from backend.domains.intake.router import router as intake_router
from backend.domains.slack.router import router as slack_router
from backend.domains.slack.socket_worker import start_slack_integration, stop_slack_integration
from backend.domains.slack.transport import channel_status
from backend.domains.staffing.router import router as staffing_router
from backend.domains.talent.router import router as talent_router
from backend.domains.talent.router import taxonomy_router

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    ensure_db_seeded()
    start_slack_integration()
    try:
        yield
    finally:
        stop_slack_integration()


app = FastAPI(
    title="Mistral Staffing API",
    version="1.0.0",
    description="AI-native staffing workflow engine — Pragmatic Domain Slices, SQLite/FTS5, & Mistral AI SDK v3.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, object]:
    """Read-only health probe (never triggers schema DDL or seeding writes)."""
    conn = connect()
    try:
        stats = get_db_stats(conn)
    finally:
        conn.close()
    return {
        "status": "ok",
        "env": settings.app_env,
        "mistral_configured": is_mistral_configured(settings.mistral_api_key),
        "channel": channel_status(),
        "database": stats,
    }


# Mount domain routers
app.include_router(intake_router)
app.include_router(staffing_router)
app.include_router(talent_router)
app.include_router(taxonomy_router)
app.include_router(briefs_router)
app.include_router(analytics_router)
app.include_router(slack_router)

# Serve built Vite React frontend if present (single-command production mode)
frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
