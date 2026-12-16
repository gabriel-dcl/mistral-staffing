"""Direct Manual Staffing Request Edit Service (`PATCH /api/staffing/requests/{id}`).

Separates UI manual editing & R3 completeness recomputation from plan lifecycle
mutations in `plan_service.py`.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from backend.core.db import ensure_skill_id, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.core.taxonomy import CANONICAL_LANGUAGES, CANONICAL_SKILL_SLUGS
from backend.core.utils import (
    infer_region_from_city,
    normalize_city_name,
    normalize_slug,
    parse_iso_date,
)
from backend.domains.staffing.coverage import sync_project_contract_bounds
from backend.domains.staffing.plans.lifecycle_helpers import (
    restore_request_status_after_proposal_cleared,
    supersede_request_active_plans,
)


def _apply_project_level_patch(
    conn: sqlite3.Connection,
    project_id: str,
    updates: dict[str, Any],
    now_iso: str,
) -> None:
    proj_sets: list[str] = []
    proj_vals: list[Any] = []
    if "customer_name" in updates and updates["customer_name"] is not None:
        clean_cust = str(updates["customer_name"]).strip()
        if clean_cust:
            proj_sets.append("customer_name = ?")
            proj_vals.append(clean_cust)
    if "project_title" in updates and updates["project_title"] is not None:
        proj_sets.append("title = ?")
        proj_vals.append(str(updates["project_title"]).strip())
    if "contract_value_usd" in updates:
        val = updates["contract_value_usd"]
        if val is not None and float(val) < 0:
            raise DomainValidationError("contract_value_usd must be >= 0.")
        proj_sets.append("contract_value_usd = ?")
        proj_vals.append(float(val) if val is not None else None)
    if proj_sets:
        proj_sets.append("updated_at = ?")
        proj_vals.extend([now_iso, project_id])
        conn.execute(f"UPDATE projects SET {', '.join(proj_sets)} WHERE id = ?", proj_vals)


def _validate_and_resolve_dates(
    req: sqlite3.Row,
    updates: dict[str, Any],
) -> tuple[str | None, str | None, str | None]:
    start_date = updates["start_date"] if "start_date" in updates else req["start_date"]
    end_date = updates["end_date"] if "end_date" in updates else req["end_date"]
    dates_actually_changed = (
        ("start_date" in updates and (updates["start_date"] or None) != (req["start_date"] or None))
        or ("end_date" in updates and (updates["end_date"] or None) != (req["end_date"] or None))
    )
    if "workshop_datetime_iso" in updates:
        ws_dt = updates["workshop_datetime_iso"]
    elif dates_actually_changed:
        # Caller genuinely changed start_date/end_date on a workshop -> do not snap back to stale workshop_datetime_utc!
        ws_dt = None
    else:
        # Preserve exact workshop timestamp when only unrelated fields (e.g. region/customer) were submitted (P1.4)
        ws_dt = req["workshop_datetime_utc"]

    if ws_dt:
        ws_d = parse_iso_date(str(ws_dt))
        if ws_d is None:
            raise DomainValidationError(f"Invalid workshop_datetime_iso: {ws_dt}")
        return ws_d.isoformat(), ws_d.isoformat(), str(ws_dt)

    s_d = parse_iso_date(str(start_date)) if start_date else None
    e_d = parse_iso_date(str(end_date)) if end_date else None
    if start_date and s_d is None:
        raise DomainValidationError(f"Invalid start_date: {start_date}")
    if end_date and e_d is None:
        raise DomainValidationError(f"Invalid end_date: {end_date}")
    if s_d and e_d and e_d < s_d:
        raise DomainValidationError(f"end_date ({end_date}) cannot be before start_date ({start_date}).")
    return (s_d.isoformat() if s_d else None), (e_d.isoformat() if e_d else None), None


def _compute_missing_blocking_fields(
    *,
    kind: str,
    adhoc_hours: float,
    ws_dt: str | None,
    start_date: str | None,
    end_date: str | None,
    region: str | None,
    work_mode: str | None,
    city: str | None,
    skills_summary: str,
) -> list[str]:
    missing: list[str] = []
    if kind == "workshop":
        if adhoc_hours <= 0.0:
            missing.append("adhoc_hours")
        if not ws_dt and not start_date:
            missing.append("workshop_datetime_iso")
    else:
        if not start_date:
            missing.append("start_date")
        if not end_date:
            missing.append("end_date")
    if not region:
        missing.append("region")
    if not work_mode:
        missing.append("work_mode")
    if work_mode in ("hard_onsite", "hybrid") and not city:
        missing.append("city")
    if not skills_summary.strip():
        missing.append("skills")
    return missing


def patch_staffing_request(
    conn: sqlite3.Connection,
    request_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Direct manual UI edit on a staffing request (recomputes R3 completeness & supersedes stale proposals)."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")
    cur_status = str(req["status"])
    if cur_status == "cancelled":
        raise ConflictError(f"Cannot edit cancelled staffing request {request_id}.")
    request_fields_touched = bool(set(updates.keys()) - {"customer_name", "project_title", "contract_value_usd"})
    if cur_status in ("confirmed", "partial") and request_fields_touched and set(updates.keys()) - {"customer_name", "project_title", "contract_value_usd", "exclusive_focus"}:
        raise ConflictError(
            f"Cannot manually PATCH structural specs on {cur_status} request {request_id}. Use Change of Plan (T2) to preserve R7 history."
        )

    project_id = str(req["project_id"])
    _apply_project_level_patch(conn, project_id, updates, now_iso)

    kind = str(req["kind"])
    headcount = int(updates["headcount_needed"]) if updates.get("headcount_needed") is not None else int(req["headcount_needed"])
    if headcount < 1:
        raise DomainValidationError("headcount_needed must be >= 1.")

    work_mode = updates["work_mode"] if "work_mode" in updates else req["work_mode"]
    fte = float(updates["fte_per_slot"]) if updates.get("fte_per_slot") is not None else float(req["fte_per_slot"])
    if kind == "workshop":
        if fte < 0.0 or fte > 1.0:
            raise DomainValidationError("fte_per_slot must be between 0.0 and 1.0.")
        if work_mode == "hard_onsite" and fte < 0.5:
            fte = 0.5
    elif fte <= 0.0 or fte > 1.0:
        raise DomainValidationError("fte_per_slot must be > 0.0 and <= 1.0 for delivery/scoping.")

    adhoc_hours = (
        float(updates["adhoc_hours"])
        if updates.get("adhoc_hours") is not None
        else float(req["adhoc_hours"] or 0.0)
    )
    if adhoc_hours < 0.0:
        raise DomainValidationError("adhoc_hours must be >= 0.")

    start_date, end_date, ws_dt = _validate_and_resolve_dates(req, updates)

    old_region = str(req["region"] or "").upper()
    region = updates["region"] if "region" in updates else req["region"]
    region_changed = bool(region and old_region and str(region).upper() != old_region)
    if "city" in updates:
        raw_city = updates["city"]
    elif region_changed:
        raw_city = None
    else:
        raw_city = req["city"]
    city = None if work_mode == "remote_ok" else normalize_city_name(raw_city)
    if (region is None or region == "GLOBAL") and city:
        inferred = infer_region_from_city(city)
        if inferred:
            region = inferred

    min_seniority = updates["min_seniority"] if "min_seniority" in updates else req["min_seniority"]
    exclusive_focus = (
        bool(updates["exclusive_focus"]) if "exclusive_focus" in updates else bool(req["exclusive_focus"])
    )

    skills_summary = str(req["skills_summary"] or "")
    exp = json.loads(req["search_expansion_json"] or "{}")
    skills_changed = False
    if "primary_skill_slugs" in updates and updates["primary_skill_slugs"] is not None:
        norm_skills = list(dict.fromkeys(normalize_slug(s) for s in updates["primary_skill_slugs"] if normalize_slug(s)))
        existing_skill_rows = conn.execute(
            """
            SELECT s.slug, COALESCE(rs.weight, 1.0) AS weight
            FROM request_skills rs JOIN skills s ON s.id = rs.skill_id
            WHERE rs.request_id = ? AND rs.requirement_type = 'must_have'
            """,
            (request_id,),
        ).fetchall()
        existing_weights = {str(r["slug"]): float(r["weight"]) for r in existing_skill_rows}
        existing_summary_set = {
            normalize_slug(s) for s in skills_summary.split(",") if normalize_slug(s)
        }
        existing_skill_set = set(existing_weights.keys()) | existing_summary_set
        if set(norm_skills) != existing_skill_set:
            skills_changed = True
            canonical_prim = [s for s in norm_skills if s in CANONICAL_SKILL_SLUGS]
            emerging_prim = [s for s in norm_skills if s not in CANONICAL_SKILL_SLUGS]
            prev_weighted = dict(exp.get("weighted_skills") or {})
            conn.execute(
                "DELETE FROM request_skills WHERE request_id = ?",
                (request_id,),
            )
            new_weighted: dict[str, float] = {}
            for sk in norm_skills:
                sk_id = ensure_skill_id(conn, sk)
                w = float(existing_weights.get(sk, prev_weighted.get(sk, 1.0)))
                conn.execute(
                    "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', ?)",
                    (request_id, sk_id, w),
                )
                if sk in CANONICAL_SKILL_SLUGS:
                    new_weighted[sk] = w
            exp["explicit_primary_skills"] = canonical_prim
            exp["emerging_skills"] = emerging_prim
            exp["weighted_skills"] = new_weighted
            exp["expanded_from_jobs"] = []
            skills_summary = ", ".join(norm_skills)

    languages_changed = False
    if "required_languages" in updates and updates["required_languages"] is not None:
        validated_langs: list[tuple[str, str]] = []
        for lg in updates["required_languages"]:
            code = str(lg["language_code"]).strip().lower()[:2]
            level = str(lg.get("min_level", "fluent")).strip().lower()
            if code not in CANONICAL_LANGUAGES:
                raise DomainValidationError(
                    f"Unsupported language_code '{code}'. Valid ISO codes: {', '.join(sorted(CANONICAL_LANGUAGES))}."
                )
            if level not in ("conversational", "fluent", "native"):
                raise DomainValidationError(f"Invalid language min_level '{level}'.")
            validated_langs.append((code, level))
        existing_langs = sorted(
            (str(r["language_code"]).strip().lower(), str(r["min_level"]).strip().lower())
            for r in conn.execute(
                "SELECT language_code, min_level FROM request_languages WHERE request_id = ?", (request_id,)
            ).fetchall()
        )
        if sorted(set(validated_langs)) != existing_langs:
            languages_changed = True
            conn.execute("DELETE FROM request_languages WHERE request_id = ?", (request_id,))
            for code, level in validated_langs:
                conn.execute(
                    "INSERT OR IGNORE INTO request_languages (request_id, language_code, min_level) VALUES (?, ?, ?)",
                    (request_id, code, level),
                )

    structural_changed = any(
        [
            headcount != int(req["headcount_needed"]),
            abs(fte - float(req["fte_per_slot"] or 0.0)) > 1e-6,
            abs(adhoc_hours - float(req["adhoc_hours"] or 0.0)) > 1e-6,
            (start_date or None) != (req["start_date"] or None),
            (end_date or None) != (req["end_date"] or None),
            (ws_dt or None) != (req["workshop_datetime_utc"] or None),
            (str(region).upper() if region else None) != (str(req["region"]).upper() if req["region"] else None),
            (str(city).lower() if city else None) != (str(req["city"]).lower() if req["city"] else None),
            (work_mode or None) != (req["work_mode"] or None),
            (min_seniority or None) != (req["min_seniority"] or None),
            bool(exclusive_focus) != bool(req["exclusive_focus"]),
            skills_changed,
            languages_changed,
        ]
    )

    missing = _compute_missing_blocking_fields(
        kind=kind,
        adhoc_hours=adhoc_hours,
        ws_dt=ws_dt,
        start_date=start_date,
        end_date=end_date,
        region=region,
        work_mode=work_mode,
        city=city,
        skills_summary=skills_summary,
    )

    new_status = cur_status
    if cur_status in ("needs_info", "ready", "unfilled"):
        new_status = "needs_info" if missing else "ready"
    elif cur_status == "proposed" and structural_changed:
        supersede_request_active_plans(conn, request_id, now_iso)
        restored = restore_request_status_after_proposal_cleared(conn, request_id, now_iso)
        new_status = "needs_info" if (missing and restored == "ready") else restored

    ready_at_sql = "COALESCE(ready_at, ?)" if new_status == "ready" else "ready_at"
    params: list[Any] = [
        headcount,
        fte,
        adhoc_hours,
        start_date,
        end_date,
        ws_dt,
        region,
        city,
        work_mode,
        min_seniority,
        1 if exclusive_focus else 0,
        skills_summary,
        json.dumps(exp, ensure_ascii=False),
        json.dumps(missing, ensure_ascii=False),
        new_status,
    ]
    if new_status == "ready":
        params.append(now_iso)
    params.extend([now_iso, request_id])

    conn.execute(
        f"""
        UPDATE staffing_requests
        SET headcount_needed = ?, fte_per_slot = ?, adhoc_hours = ?,
            start_date = ?, end_date = ?, workshop_datetime_utc = ?,
            region = ?, city = ?, work_mode = ?, min_seniority = ?,
            exclusive_focus = ?, skills_summary = ?, search_expansion_json = ?,
            missing_blocking_fields_json = ?, status = ?, ready_at = {ready_at_sql},
            updated_at = ?
        WHERE id = ?
        """,
        params,
    )
    if "exclusive_focus" in updates:
        any_ex = int(
            conn.execute(
                "SELECT COUNT(*) FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' AND exclusive_focus = 1",
                (project_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "UPDATE projects SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
            (1 if any_ex > 0 else 0, now_iso, project_id),
        )
    if "start_date" in updates or "end_date" in updates or "workshop_datetime_iso" in updates:
        sync_project_contract_bounds(conn, project_id, now_iso)
    log_activity(
        conn,
        entity_type="request",
        entity_id=request_id,
        event_type="REQUEST_MANUALLY_UPDATED",
        actor_role="staffing_manager",
        payload={"updated_fields": sorted(updates.keys()), "status": new_status, "missing": missing},
    )
    event_bus.publish(
        "request_updated",
        {"request_id": request_id, "project_id": project_id, "status": new_status},
    )
    return {
        "request_id": request_id,
        "project_id": project_id,
        "status": new_status,
        "missing_blocking_fields": missing,
    }
