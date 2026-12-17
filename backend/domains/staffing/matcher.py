"""Deterministic 420+ Talent Matcher (Structured Agentic Search over 3NF SQL + FTS5).

Zero LLM calls here. Executes the structured search plan (primary_skills + adjacent_skills +
FTS5 bio_keywords) with 100% explainable scoring and hard R2/R4/R5/R6 constraints.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from backend.core.utils import normalize_city_name
from backend.domains.talent.capacity import (
    REGION_DEFAULT_TZ,
    FreeSegment,
    ProposedCollision,
    compute_person_window_availability,
    parse_date,
    timezone_overlap_hours,
)

SENIORITY_RANK = {"mid": 1, "senior": 2, "staff": 3, "principal": 4}
LANG_LEVEL_RANK = {"conversational": 1, "fluent": 2, "native": 3}


@dataclass
class CandidateMatch:
    person_id: str
    full_name: str
    role_title: str
    seniority: str
    region: str
    city: str
    timezone_offset_utc: float
    timezone_overlap_hours: float
    open_to_adhoc: bool
    fit_score: float
    skill_score: float
    availability_status: str  # "full" | "partial" | "adhoc_eligible" | "unavailable"
    min_free_fte: float
    avg_free_fte: float
    free_segments: list[FreeSegment] = field(default_factory=list)
    advisor_free_segments: list[FreeSegment] = field(default_factory=list)
    proposed_collisions: list[ProposedCollision] = field(default_factory=list)
    matched_primary_skills: dict[str, int] = field(default_factory=dict)
    matched_adjacent_skills: dict[str, int] = field(default_factory=dict)
    fts_bio_matched: bool = False
    continuity_from_preceding: bool = False
    explanation: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize a ranked `CandidateMatch` (scores, free segments, collisions, explanations) for API/UI payloads."""
        return {
            "person_id": self.person_id,
            "full_name": self.full_name,
            "role_title": self.role_title,
            "seniority": self.seniority,
            "region": self.region,
            "city": self.city,
            "timezone_offset_utc": self.timezone_offset_utc,
            "timezone_overlap_hours": self.timezone_overlap_hours,
            "open_to_adhoc": self.open_to_adhoc,
            "fit_score": round(self.fit_score, 1),
            "skill_score": round(self.skill_score, 1),
            "availability_status": self.availability_status,
            "min_free_fte": self.min_free_fte,
            "avg_free_fte": self.avg_free_fte,
            "free_segments": [
                {
                    "start_date": s.start_date.isoformat(),
                    "end_date": s.end_date.isoformat(),
                    "working_days": s.working_days,
                    "min_free_fte": s.min_free_fte,
                }
                for s in self.free_segments
            ],
            "proposed_collisions": [
                {
                    "alloc_id": c.alloc_id,
                    "request_id": c.request_id,
                    "customer_name": c.customer_name,
                    "contract_value_usd": c.contract_value_usd,
                    "start_date": c.start_date,
                    "end_date": c.end_date,
                }
                for c in self.proposed_collisions
            ],
            "matched_primary_skills": self.matched_primary_skills,
            "matched_adjacent_skills": self.matched_adjacent_skills,
            "fts_bio_matched": self.fts_bio_matched,
            "continuity_from_preceding": self.continuity_from_preceding,
            "explanation": self.explanation,
            "warnings": self.warnings,
        }


_GENERIC_BIO_STOPWORDS = frozenset(
    {
        "design",
        "designs",
        "designer",
        "user",
        "experience",
        "interface",
        "product",
        "engineering",
        "engineer",
        "system",
        "systems",
        "platform",
        "project",
        "service",
        "services",
        "architecture",
        "architect",
        "audit",
        "team",
        "solution",
        "solutions",
        "development",
        "developer",
        "application",
        "applications",
        "enterprise",
        "cloud",
        "scale",
    }
)
_SHORT_TECH_ACRONYMS = frozenset({"ux", "ui", "qa", "ml", "cv", "rl", "go", "bi", "ar", "vr", "3d"})


def _fts_bio_hits(conn: sqlite3.Connection, keywords: list[str]) -> set[str]:
    """Query SQLite FTS5 (`people_fts`) for specialists whose role title or bio matches extracted keywords.

    Keeps multi-word phrases quoted (preventing generic words like 'design' from false-matching),
    uses exact token matches for short tech acronyms (`ux`, `ml`, `cv`), and prefix matching (`tok*`)
    for specific 3+ char terms outside `_GENERIC_BIO_STOPWORDS`. Returns matching `person_id`s.
    """
    clauses: list[str] = []
    for kw in keywords:
        words = re.findall(r"[a-zA-Z0-9]+", str(kw).lower())
        if not words:
            continue
        if len(words) >= 2:
            # Keep multi-word phrases intact (e.g. "user experience", "product design") so
            # generic words like "design" never false-match unrelated bios!
            clauses.append('"' + " ".join(words) + '"')
        else:
            tok = words[0]
            if tok in _SHORT_TECH_ACRONYMS:
                clauses.append(f'"{tok}"')
            elif len(tok) >= 3 and tok not in _GENERIC_BIO_STOPWORDS:
                clauses.append(f'"{tok}"*')
    if not clauses:
        return set()
    query = " OR ".join(dict.fromkeys(clauses))
    try:
        rows = conn.execute(
            "SELECT person_id FROM people_fts WHERE people_fts MATCH ?",
            (query,),
        ).fetchall()
        return {str(r["person_id"]) for r in rows}
    except sqlite3.OperationalError:
        return set()


def match_candidates_for_request(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    override_start_date: dt.date | str | None = None,
    override_end_date: dt.date | str | None = None,
    allow_cross_region: bool = False,
    min_tz_overlap_hours: float = 3.0,
    include_unavailable: bool = False,
    limit: int = 25,
) -> list[CandidateMatch]:
    """Deterministically rank the 420-specialist pool for a staffing request (0 LLM, < 30ms).

    Pipeline executed per active specialist:
    1. Exclude specialists who previously declined this exact request (`declined_with_constraint`).
    2. Hard filters: city (for `hard_onsite`), region / `GLOBAL` / cross-region TZ overlap (`>= 3h`),
       minimum seniority (`SENIORITY_RANK`), and required language proficiency (`LANG_LEVEL_RANK`).
    3. Relevance scoring (`skill_score` 0..100): weighted dot-product over canonical `must_have` skills
       (explicit `1.5` vs job-expanded `0.6*w`) + adjacent skills + SQLite FTS5 bio keyword bonus (`+13`).
       Pure out-of-catalog/emerging asks require a real `people_fts` bio hit (zero fabricated matches).
    4. Exact capacity & R2/R4/R5 availability check via `compute_person_window_availability()`
       (`1.0 - time_off - SUM(confirmed)`, plus `exclusive_focus` & weekly ad-hoc caps on remote workshops).
    5. Composite `fit_score` (0..100): `skill_score` + continuity bonus from preceding phase (`+10`)
       + local hub/region bonuses (`+5`/`+4`) - penalties for partial/unavailable or `open_to_adhoc=false`.
    6. Sort: `full`/`adhoc_eligible` before `partial` before `unavailable`, then `fit_score` desc, then name.
    """
    req = conn.execute(
        """
        SELECT sr.*, p.customer_name, p.contract_value_usd
        FROM staffing_requests sr
        JOIN projects p ON p.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None:
        raise ValueError(f"Staffing request not found: {request_id}")
    if req["status"] == "needs_info":
        return []

    kind = str(req["kind"])
    work_mode = str(req["work_mode"] or "remote_ok")
    req_region = str(req["region"] or "EMEA")
    req_city = normalize_city_name(str(req["city"])) if req["city"] else None
    min_seniority = str(req["min_seniority"]) if req["min_seniority"] else None
    fte_needed = float(req["fte_per_slot"] or 0.0)
    adhoc_hours = float(req["adhoc_hours"] or 0.0)
    if kind == "workshop" and work_mode == "hard_onsite" and fte_needed < 0.5:
        fte_needed = 0.5

    raw_start = override_start_date or req["start_date"] or (
        str(req["workshop_datetime_utc"])[:10] if req["workshop_datetime_utc"] else None
    )
    raw_end = override_end_date or req["end_date"] or raw_start
    if not raw_start or not raw_end:
        return []
    start_d = parse_date(raw_start)
    end_d = parse_date(raw_end)

    # Skills & weighted expansion (100% pure skills — jobs already expanded into weighted skills at intake!)
    req_skill_rows = conn.execute(
        """
        SELECT s.slug, rs.requirement_type, COALESCE(rs.weight, 1.0) AS weight
        FROM request_skills rs
        JOIN skills s ON s.id = rs.skill_id
        WHERE rs.request_id = ?
        """,
        (request_id,),
    ).fetchall()
    expansion = json.loads(req["search_expansion_json"] or "{}")
    emerging_skills = [str(s) for s in expansion.get("emerging_skills", []) if str(s).strip()]
    emerging_set = set(emerging_skills)
    primary_weights: dict[str, float] = {
        str(r["slug"]): float(r["weight"])
        for r in req_skill_rows
        if r["requirement_type"] == "must_have" and str(r["slug"]) not in emerging_set
    }
    primary_slugs = list(primary_weights.keys())
    nice_slugs = [str(r["slug"]) for r in req_skill_rows if r["requirement_type"] == "nice_to_have"]
    adjacent_slugs = list(
        dict.fromkeys(nice_slugs + [str(s) for s in expansion.get("adjacent_skill_slugs", [])])
    )
    bio_keywords = (
        [str(k) for k in expansion.get("bio_keywords", [])]
        + [s.replace("_", " ") for s in primary_slugs]
        + [s.replace("_", " ") for s in emerging_skills]
    )
    # For pure emerging-skill asks (e.g. UX/UI for EDF), strip the customer name from bio keywords
    # so mentioning "EDF" in an energy engineer's bio never falsely counts as a UX/UI match!
    if not primary_slugs and emerging_skills:
        cust_tokens = {tok.strip().lower() for tok in str(req["customer_name"] or "").split() if len(tok.strip()) >= 2}
        bio_keywords = [k for k in bio_keywords if k.strip().lower() not in cust_tokens]

    # Required languages
    req_langs = conn.execute(
        "SELECT language_code, min_level FROM request_languages WHERE request_id = ?",
        (request_id,),
    ).fetchall()

    # Continuity people from preceded_by_request_id (e.g. scoping -> delivery)
    continuity_people: set[str] = set()
    if req["preceded_by_request_id"]:
        prev_rows = conn.execute(
            """
            SELECT person_id FROM allocations
            WHERE request_id = ? AND status IN ('proposed', 'confirmed', 'completed')
            """,
            (req["preceded_by_request_id"],),
        ).fetchall()
        continuity_people = {str(r["person_id"]) for r in prev_rows}

    # Exclude specialists who explicitly declined this specific request (reactive decline loop)
    declined_people: set[str] = {
        str(r["person_id"])
        for r in conn.execute(
            """
            SELECT DISTINCT person_id FROM allocations
            WHERE request_id = ? AND staff_approval_status = 'declined_with_constraint'
            """,
            (request_id,),
        ).fetchall()
    }

    # Fetch active people with hard location & seniority filters
    people_rows = conn.execute("SELECT * FROM people WHERE is_active = 1").fetchall()
    person_skills_map: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        """
        SELECT ps.person_id, s.slug, ps.proficiency
        FROM person_skills ps
        JOIN skills s ON s.id = ps.skill_id
        """
    ).fetchall():
        person_skills_map.setdefault(str(row["person_id"]), {})[str(row["slug"])] = int(row["proficiency"])

    person_langs_map: dict[str, dict[str, int]] = {}
    for row in conn.execute("SELECT person_id, language_code, level FROM person_languages").fetchall():
        person_langs_map.setdefault(str(row["person_id"]), {})[str(row["language_code"]).lower()] = (
            LANG_LEVEL_RANK.get(str(row["level"]), 1)
        )

    fts_hits = _fts_bio_hits(conn, bio_keywords)
    is_global_region = req_region == "GLOBAL"
    target_tz = REGION_DEFAULT_TZ.get(req_region, 1.0)
    is_remote_workshop = kind == "workshop" and work_mode == "remote_ok"

    matches: list[CandidateMatch] = []
    for p in people_rows:
        pid = str(p["id"])
        if pid in declined_people:
            continue
        p_region = str(p["region"])
        p_city = str(p["city"])
        p_tz = float(p["timezone_offset_utc"])
        p_sen = str(p["seniority"])
        tz_ov = 8.0 if is_global_region else timezone_overlap_hours(p_tz, target_tz)

        # Hard Filter 1: City for hard_onsite (Variant 1C, 1F-Pénurie, 2C), or Region unless GLOBAL
        if work_mode == "hard_onsite" and req_city:
            if p_city.lower() != req_city.lower():
                continue
        elif is_global_region:
            # Explicit worldwide / region-agnostic remote request: open across all 4 regions!
            pass
        elif not allow_cross_region:
            if p_region != req_region:
                continue
        else:
            if work_mode != "remote_ok" or tz_ov < min_tz_overlap_hours:
                continue

        # Hard Filter 2: Minimum Seniority
        if min_seniority and SENIORITY_RANK.get(p_sen, 1) < SENIORITY_RANK.get(min_seniority, 1):
            continue

        # Hard Filter 3: Required Languages
        p_langs = person_langs_map.get(pid, {})
        lang_ok = True
        for rl in req_langs:
            code = str(rl["language_code"]).lower()
            req_rank = LANG_LEVEL_RANK.get(str(rl["min_level"]), 2)
            if p_langs.get(code, 0) < req_rank:
                lang_ok = False
                break
        if not lang_ok:
            continue

        # Skill + FTS relevance scoring
        p_skills = person_skills_map.get(pid, {})
        matched_primary = {s: p_skills[s] for s in primary_slugs if s in p_skills}
        matched_adj = {s: p_skills[s] for s in adjacent_slugs if s in p_skills and s not in matched_primary}
        bio_hit = pid in fts_hits

        # Must have at least 1 relevant skill OR bio match whenever skills/emerging requirements exist.
        # Critically, when the ONLY core requirement is an out-of-catalog / emerging skill (primary_slugs=[]),
        # require an actual bio_hit — matching an adjacent industry (e.g. energy_utilities) or neighbor
        # (e.g. frontend_react) alone must NEVER fabricate a fake UX/UI or Quantum candidate!
        if not primary_slugs and emerging_skills:
            if not bio_hit:
                continue
        else:
            has_skill_requirement = bool(primary_slugs or emerging_skills or adjacent_slugs or bio_keywords)
            if has_skill_requirement and not matched_primary and not matched_adj and not bio_hit:
                continue

        if primary_weights:
            # Weighted dot-product over pure skills: explicit specialty skills (weight 1.5) naturally
            # lead while ALL job-expanded skills (weight 0.48-1.0) contribute smoothly without dilution!
            total_w = sum(primary_weights.values())
            primary_ratio = (
                sum(primary_weights[s] * prof for s, prof in matched_primary.items()) / (total_w * 5.0)
                if total_w > 0.0
                else 0.0
            )
        elif emerging_skills:
            # Emerging / non-taxonomy skill (e.g. UX/UI, GRPO): require real bio match instead of a fake 0.7 baseline
            primary_ratio = 0.85 if bio_hit else 0.0
        else:
            primary_ratio = 0.7
        adj_ratio = (
            min(1.0, sum(matched_adj.values()) / max(1.0, len(adjacent_slugs) * 4.0))
            if adjacent_slugs
            else 0.0
        )
        primary_pts = 65.0 if adjacent_slugs else 77.0
        adj_pts = 22.0 if adjacent_slugs else 0.0
        skill_score = min(100.0, round(primary_ratio * primary_pts + adj_ratio * adj_pts + (13.0 if bio_hit else 0.0), 1))

        # Exact R2/R4/R5 Availability check
        av = compute_person_window_availability(
            conn,
            pid,
            start_d,
            end_d,
            min_fte_for_segments=max(0.25, fte_needed),
            exclude_request_id=request_id,
        )

        warnings: list[str] = []
        explanation: list[str] = []
        open_to_adhoc = bool(p["open_to_adhoc"])
        max_adhoc = float(p["max_adhoc_hours_per_week"] or 4.0)

        if is_remote_workshop:
            # Variant 2A / 2B rules: exclusive_focus HARD BLOCKS, weekly adhoc cap & full-day PTO HARD BLOCK
            if av.has_exclusive_focus_conflict:
                continue
            if av.max_pto_fte >= 1.0 - 1e-6:
                continue
            if av.weekly_adhoc_hours + adhoc_hours > max_adhoc:
                continue
            avail_status = "adhoc_eligible"
            if av.min_free_fte < 0.25:
                explanation.append("Staffed 100% on non-exclusive project — eligible for 1h remote call (R2)")
            else:
                explanation.append(f"{int(av.min_free_fte * 100)}% free capacity")
            if not open_to_adhoc:
                warnings.append("Prefers to avoid ad-hoc multitasking (open_to_adhoc=false)")
        else:
            if av.min_free_fte + 1e-6 >= fte_needed:
                avail_status = "full"
                explanation.append(f"100% window coverage ({int(av.min_free_fte * 100)}% min free FTE)")
            elif any(seg.working_days >= 10 for seg in av.free_segments):
                avail_status = "partial"
                best_seg = max(av.free_segments, key=lambda s: s.working_days)
                explanation.append(
                    f"Partial availability: {best_seg.start_date.isoformat()} to {best_seg.end_date.isoformat()} ({best_seg.working_days} working days)"
                )
            else:
                avail_status = "unavailable"
                if not include_unavailable:
                    continue

        if av.proposed_collisions:
            for col in av.proposed_collisions:
                val_txt = f"${int(col.contract_value_usd):,}" if col.contract_value_usd else "TBD"
                warnings.append(
                    f"Soft-hold collision (R5): PROPOSED on {col.customer_name} ({val_txt}, {col.start_date} -> {col.end_date})"
                )
        if av.concurrent_projects >= int(p["max_concurrent_projects"] or 3):
            warnings.append(f"Context-switching alert: already on {av.concurrent_projects} concurrent projects")

        for sk, prof in matched_primary.items():
            explanation.append(f"Exact skill `{sk}` ({prof}/5)")
        for sk, prof in list(matched_adj.items())[:2]:
            explanation.append(f"Adjacent skill `{sk}` ({prof}/5)")
        if bio_hit:
            explanation.append("FTS5 bio keyword match")

        has_continuity = pid in continuity_people
        if has_continuity:
            explanation.append("Continuity bonus: already staffed on preceding phase")

        # Final composite fit score (0..100)
        fit = skill_score
        if has_continuity:
            fit += 10.0
        if work_mode == "hybrid" and req_city:
            if p_city.lower() == req_city.lower():
                fit += 5.0
                explanation.append(f"Local city hub match ({p_city})")
            else:
                warnings.append(f"Based in {p_city} — travel/commute required for hybrid {req_city}")
        if p_region == req_region:
            fit += 4.0
        elif tz_ov >= 3.0:
            explanation.append(f"Cross-region {p_region} ({tz_ov:.0f}h daily overlap with {req_region})")
        if is_remote_workshop and not open_to_adhoc:
            fit -= 18.0
        elif is_remote_workshop:
            # Prefer genuinely free specialists & workshop experience over 100%-booked peers on ties
            if av.min_free_fte >= 0.5:
                fit += 3.0
            if "executive_workshops" in p_skills or "presales_architecture" in p_skills:
                fit += 3.0
        if avail_status == "partial":
            fit -= 8.0
        elif avail_status == "unavailable":
            fit -= 35.0
        fit = max(0.0, min(100.0, round(fit, 1)))

        matches.append(
            CandidateMatch(
                person_id=pid,
                full_name=str(p["full_name"]),
                role_title=str(p["role_title"]),
                seniority=p_sen,
                region=p_region,
                city=p_city,
                timezone_offset_utc=p_tz,
                timezone_overlap_hours=tz_ov,
                open_to_adhoc=open_to_adhoc,
                fit_score=fit,
                skill_score=skill_score,
                availability_status=avail_status,
                min_free_fte=av.min_free_fte,
                avg_free_fte=av.avg_free_fte,
                free_segments=av.free_segments,
                advisor_free_segments=av.advisor_free_segments,
                proposed_collisions=av.proposed_collisions,
                matched_primary_skills=matched_primary,
                matched_adjacent_skills=matched_adj,
                fts_bio_matched=bio_hit,
                continuity_from_preceding=has_continuity,
                explanation=explanation,
                warnings=warnings,
            )
        )

    # Sort: full/adhoc_eligible before partial before unavailable, then fit_score desc, then name asc
    status_order = {"full": 0, "adhoc_eligible": 0, "partial": 1, "unavailable": 2}
    matches.sort(key=lambda m: (status_order.get(m.availability_status, 3), -m.fit_score, m.full_name))
    return matches[:limit]
