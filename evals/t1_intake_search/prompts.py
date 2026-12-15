"""Re-export production intake prompts from backend (single source of truth)."""

from backend.domains.intake.prompts import INTAKE_PROMPTS as PROMPTS

__all__ = ["PROMPTS"]
