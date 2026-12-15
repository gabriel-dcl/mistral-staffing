"""Re-export canonical taxonomy from backend (single source of truth, zero duplication)."""

from backend.shared.taxonomy import (
    CANONICAL_LANGUAGES,
    CANONICAL_REGIONS,
    CANONICAL_SKILL_SLUGS,
    CANONICAL_SKILLS,
    CanonicalSkill,
    format_taxonomy_for_prompt,
)

__all__ = [
    "CANONICAL_LANGUAGES",
    "CANONICAL_REGIONS",
    "CANONICAL_SKILLS",
    "CANONICAL_SKILL_SLUGS",
    "CanonicalSkill",
    "format_taxonomy_for_prompt",
]
