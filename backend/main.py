"""Mistral Staffing FastAPI Application — Pragmatic Domain Slices Entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.adapters.channel import channel_status
from backend.core.config import get_settings
from backend.core.seed import ensure_db_seeded
from backend.domains.analytics.router import router as analytics_router
from backend.domains.briefs.router import router as briefs_router
from backend.domains.intake.router import router as intake_router
from backend.domains.staffing.router import router as staffing_router
from backend.domains.talent.router import router as talent_router

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    ensure_db_seeded()
    yield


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
    stats = ensure_db_seeded()
    return {
        "status": "ok",
        "env": settings.app_env,
        "mistral_configured": bool(
            settings.mistral_api_key and settings.mistral_api_key != "your_mistral_api_key_here"
        ),
        "channel": channel_status(),
        "database": stats,
    }


# Mount domain routers
app.include_router(intake_router)
app.include_router(staffing_router)
app.include_router(talent_router)
app.include_router(briefs_router)
app.include_router(analytics_router)

# Serve built Vite React frontend if present (single-command production mode)
frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
