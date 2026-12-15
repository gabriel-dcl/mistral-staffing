"""Re-export production intake prompts from backend (single source of truth)."""

from backend.agents.prompts import INTAKE_PROMPTS as PROMPTS

__all__ = ["PROMPTS"]
