"""Deterministic Leadership KPIs & Systemic Governance Engine (R8 & R9 — zero LLM math).

Guarantees:
- `Staffed on Customer Contracts` strictly includes `commercial_scope = 'customer_contract'`
  and `allocations.status IN ('confirmed', 'completed')` (NEVER counts `pre_sales` scoping/workshops!).
- Exact prorated FTE across working days in the target month (naturally surfaces handover overlaps like 2.23 FTE!).
- `Contract Value / Staffed FTE` uses distinct project contract values (zero double counting across slots)
  with both monthly prorated value and annualized ACV.
- `Unfilled Demand` aggregates open FTE across `status IN ('ready', 'partial', 'unfilled')` by region & skill.
- R9 Anti-Flicage: latency metrics are strictly systemic (by workflow stage & region, NEVER per individual SM).
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from typing import Any

from backend.core.exceptions import DomainValidationError
from backend.domains.staffing.coverage import evaluate_request_coverage
from backend.domains.talent.capacity import (
    compute_prorated_fte_in_window,
    month_bounds,
    parse_date,
    working_days_between,
)

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _default_month() -> str:
    return dt.date.today().strftime("%Y-%m")


def _parse_month(month: str) -> tuple[dt.date, dt.date]:
    match = _MONTH_RE.match(month.strip())
    if not match:
        raise DomainValidationError(f"Invalid month format '{month}'. Expected YYYY-MM (e.g. '2026-03').")
    year, m = int(match.group(1)), int(match.group(2))
    return month_bounds(year, m)


def get_contract_staffing_kpis(
    conn: sqlite3.Connection,
    *,
    month: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Compute R8 Customer Contract staffing headcount, prorated FTE, utilization, and Contract Value / FTE."""
    target_month = month or _default_month()
    w_start, w_end = _parse_month(target_month)
    w_start_iso, w_end_iso = w_start.isoformat(), w_end.isoformat()

    where_region = "AND p.region = ?" if region else ""
    params_alloc: list[Any] = [w_end_iso, w_start_iso]
    if region:
        params_alloc.append(region.upper())

    rows = conn.execute(
        f"""
        SELECT a.id, a.person_id, a.start_date, a.end_date, a.allocated_fte,
               sr.id AS request_id, sr.project_id,
               pr.customer_name, pr.contract_value_usd,
               COALESCE(a.completed_contract_start, pr.contract_start_date) AS contract_start_date,
               COALESCE(a.completed_contract_end, pr.contract_end_date) AS contract_end_date,
               p.region AS person_region
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        JOIN projects pr ON pr.id = sr.project_id
        JOIN people p ON p.id = a.person_id
        WHERE COALESCE(a.completed_commercial_scope, sr.commercial_scope) = 'customer_contract'
          AND a.status IN ('confirmed', 'completed')
          AND a.start_date <= ?
          AND a.end_date >= ?
          {where_region}
        ORDER BY a.start_date, a.id
        """,
        params_alloc,
    ).fetchall()

    distinct_people: set[str] = set()
    total_staffed_fte = 0.0
    by_region_people: dict[str, set[str]] = {}
    by_region_fte: dict[str, float] = {}
    distinct_projects: dict[str, dict[str, Any]] = {}

    for r in rows:
        prorated = compute_prorated_fte_in_window(
            r["start_date"], r["end_date"], float(r["allocated_fte"]), w_start, w_end
        )
        if prorated <= 0.0:
            continue
        pid = str(r["person_id"])
        reg = str(r["person_region"])
        distinct_people.add(pid)
        total_staffed_fte += prorated
        by_region_people.setdefault(reg, set()).add(pid)
        by_region_fte[reg] = by_region_fte.get(reg, 0.0) + prorated

        prj_id = str(r["project_id"])
        if prj_id not in distinct_projects:
            distinct_projects[prj_id] = {
                "project_id": prj_id,
                "customer_name": str(r["customer_name"]),
                "contract_value_usd": float(r["contract_value_usd"])
                if r["contract_value_usd"] is not None
                else 0.0,
                "start": r["contract_start_date"] or r["start_date"],
                "end": r["contract_end_date"] or r["end_date"],
                "region": reg,
            }

    # Prorate each distinct project's contract value into monthly value & ACV (R8 Variant 1A formula)
    monthly_contract_value_usd = 0.0
    annualized_acv_usd = 0.0
    total_nominal_contract_usd = 0.0
    for prj in distinct_projects.values():
        val = prj["contract_value_usd"]
        if val <= 0:
            continue
        total_nominal_contract_usd += val
        p_s, p_e = parse_date(prj["start"]), parse_date(prj["end"])
        months_span = max(1.0, round(((p_e - p_s).days + 1) / 30.4375, 2))
        monthly_val = val / months_span
        monthly_contract_value_usd += monthly_val
        annualized_acv_usd += monthly_val * 12.0

    # Active workforce headcount for utilization denominator
    hc_params: list[Any] = [region.upper()] if region else []
    hc_where = "WHERE is_active = 1 AND region = ?" if region else "WHERE is_active = 1"
    hc_rows = conn.execute(
        f"SELECT region, COUNT(*) AS cnt FROM people {hc_where} GROUP BY region", hc_params
    ).fetchall()
    active_by_region = {str(r["region"]): int(r["cnt"]) for r in hc_rows}
    total_active_hc = sum(active_by_region.values())

    staffed_fte_rounded = round(total_staffed_fte, 2)
    val_per_fte_monthly = (
        round(monthly_contract_value_usd / staffed_fte_rounded, 2) if staffed_fte_rounded > 0 else 0.0
    )
    val_per_fte_annual = (
        round(annualized_acv_usd / staffed_fte_rounded, 2) if staffed_fte_rounded > 0 else 0.0
    )

    regional_breakdown = []
    for reg_code in sorted(set(active_by_region.keys()) | set(by_region_fte.keys())):
        reg_active = active_by_region.get(reg_code, 0)
        reg_fte = round(by_region_fte.get(reg_code, 0.0), 2)
        reg_hc = len(by_region_people.get(reg_code, set()))
        util_pct = round((reg_fte / reg_active) * 100.0, 1) if reg_active > 0 else 0.0
        regional_breakdown.append(
            {
                "region": reg_code,
                "active_headcount": reg_active,
                "staffed_headcount": reg_hc,
                "staffed_fte": reg_fte,
                "bench_fte": round(max(0.0, reg_active - reg_fte), 2),
                "utilization_pct": util_pct,
            }
        )

    return {
        "month": target_month,
        "region_filter": region.upper() if region else "ALL",
        "working_days_in_month": working_days_between(w_start, w_end),
        "active_headcount": total_active_hc,
        "staffed_headcount_on_contracts": len(distinct_people),
        "staffed_fte_on_contracts": staffed_fte_rounded,
        "utilization_pct": round((staffed_fte_rounded / total_active_hc) * 100.0, 1)
        if total_active_hc > 0
        else 0.0,
        "active_customer_projects_count": len(distinct_projects),
        "total_contract_value_usd": round(total_nominal_contract_usd, 2),
        "monthly_prorated_contract_value_usd": round(monthly_contract_value_usd, 2),
        "annualized_acv_usd": round(annualized_acv_usd, 2),
        "contract_value_per_fte_monthly_usd": val_per_fte_monthly,
        "contract_value_per_fte_annual_usd": val_per_fte_annual,
        "by_region": regional_breakdown,
    }


def get_unfilled_demand(
    conn: sqlite3.Connection,
    *,
    month: str | None = None,
    region: str | None = None,
    skill_slug: str | None = None,
) -> dict[str, Any]:
    """Compute R8 Unfilled Demand (open FTE + revenue at risk) by region and canonical skill.

    Includes `'proposed'` requests because unconfirmed soft-holds do not reduce unfilled demand
    until allocations are actually `confirmed` (spec H3).
    """
    clauses = ["sr.status IN ('ready', 'proposed', 'partial', 'unfilled')", "sr.commercial_scope = 'customer_contract'"]
    params: list[Any] = []
    w_start: dt.date | None = None
    w_end: dt.date | None = None
    if month:
        w_start, w_end = _parse_month(month)
        clauses.append("(sr.start_date IS NULL OR sr.start_date <= ?)")
        clauses.append("(sr.end_date IS NULL OR sr.end_date >= ?)")
        params.extend([w_end.isoformat(), w_start.isoformat()])
    if region:
        clauses.append("sr.region = ?")
        params.append(region.upper())

    where_sql = " AND ".join(clauses)
    rows = conn.execute(
        f"""
        SELECT sr.id, sr.project_id, sr.region, sr.city, sr.work_mode, sr.status,
               sr.headcount_needed, sr.fte_per_slot, sr.start_date, sr.end_date, sr.skills_summary,
               pr.customer_name, pr.contract_value_usd
        FROM staffing_requests sr
        JOIN projects pr ON pr.id = sr.project_id
        WHERE {where_sql}
        """,
        params,
    ).fetchall()

    # Load skills per open request
    req_ids = [str(r["id"]) for r in rows]
    skills_by_req: dict[str, list[tuple[str, str]]] = {}
    if req_ids:
        ph = ",".join("?" for _ in req_ids)
        for srow in conn.execute(
            f"""
            SELECT rs.request_id, s.slug, s.category, COALESCE(rs.weight, 1.0) AS weight
            FROM request_skills rs
            JOIN skills s ON s.id = rs.skill_id
            WHERE rs.request_id IN ({ph}) AND rs.requirement_type = 'must_have'
            """,
            req_ids,
        ).fetchall():
            # Only attribute primary unfilled skill demand to core/explicit skills (weight >= 0.8)
            # so job-bundle expansion skills (0.48-0.6) don't inflate per-skill FTE counts 5x.
            if float(srow["weight"]) >= 0.8:
                skills_by_req.setdefault(str(srow["request_id"]), []).append(
                    (str(srow["slug"]), str(srow["category"]))
                )

    total_unfilled_fte = 0.0
    total_nominal_unfilled_fte = 0.0
    by_region: dict[str, dict[str, Any]] = {}
    by_region_seen_projects: dict[str, dict[str, float]] = {}
    by_skill: dict[str, dict[str, Any]] = {}
    open_requests: list[dict[str, Any]] = []
    seen_projects_risk: dict[str, float] = {}

    for r in rows:
        rid = str(r["id"])
        req_skills = skills_by_req.get(rid, [])
        slugs = [s for s, _ in req_skills]
        if skill_slug and skill_slug.lower() not in [s.lower() for s in slugs]:
            continue

        # Unified day-by-day coverage engine (P0.2 + P0.3): handles real working-day proration in `month`
        # AND exact partial-slot gaps (mid-flight cutovers, extensions, headcount expansions).
        cov = evaluate_request_coverage(conn, rid, window_start=w_start, window_end=w_end)
        open_fte = cov.prorated_open_fte
        nominal_open_fte = cov.nominal_open_fte
        if open_fte <= 0.0:
            continue

        reg = str(r["region"] or "UNSPECIFIED")
        val = float(r["contract_value_usd"]) if r["contract_value_usd"] is not None else 0.0
        pid_str = str(r["project_id"])
        total_unfilled_fte += open_fte
        total_nominal_unfilled_fte += nominal_open_fte
        seen_projects_risk[pid_str] = max(seen_projects_risk.get(pid_str, 0.0), val)

        rb = by_region.setdefault(
            reg,
            {
                "region": reg,
                "unfilled_fte": 0.0,
                "nominal_unfilled_fte": 0.0,
                "open_requests": 0,
                "revenue_at_risk_usd": 0.0,
            },
        )
        rb["unfilled_fte"] = round(rb["unfilled_fte"] + open_fte, 2)
        rb["nominal_unfilled_fte"] = round(rb["nominal_unfilled_fte"] + nominal_open_fte, 2)
        rb["open_requests"] += 1
        reg_proj_map = by_region_seen_projects.setdefault(reg, {})
        reg_proj_map[pid_str] = max(reg_proj_map.get(pid_str, 0.0), val)
        rb["revenue_at_risk_usd"] = round(sum(reg_proj_map.values()), 2)

        for sl, cat in req_skills or [("unspecified", "Other")]:
            sb = by_skill.setdefault(
                sl,
                {
                    "skill_slug": sl,
                    "category": cat,
                    "unfilled_fte": 0.0,
                    "nominal_unfilled_fte": 0.0,
                    "open_requests": 0,
                },
            )
            sb["unfilled_fte"] = round(sb["unfilled_fte"] + open_fte, 2)
            sb["nominal_unfilled_fte"] = round(sb["nominal_unfilled_fte"] + nominal_open_fte, 2)
            sb["open_requests"] += 1

        open_requests.append(
            {
                "request_id": rid,
                "customer_name": str(r["customer_name"]),
                "status": str(r["status"]),
                "region": reg,
                "city": r["city"],
                "work_mode": r["work_mode"],
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "open_fte": open_fte,
                "nominal_open_fte": nominal_open_fte,
                "contract_value_usd": val,
                "skills": slugs,
            }
        )

    return {
        "month": month or "ALL",
        "region_filter": region.upper() if region else "ALL",
        "skill_filter": skill_slug or "ALL",
        "total_unfilled_fte": round(total_unfilled_fte, 2),
        "total_nominal_unfilled_fte": round(total_nominal_unfilled_fte, 2),
        "total_revenue_at_risk_usd": round(sum(seen_projects_risk.values()), 2),
        "open_requests_count": len(open_requests),
        "by_region": sorted(by_region.values(), key=lambda x: (-x["unfilled_fte"], -x["revenue_at_risk_usd"])),
        "by_skill": sorted(by_skill.values(), key=lambda x: (-x["unfilled_fte"], -x["open_requests"])),
        "open_requests": open_requests,
    }


def _hours_between(ts_a: str | None, ts_b: str | None) -> float | None:
    if not ts_a or not ts_b:
        return None
    try:
        a = dt.datetime.fromisoformat(ts_a)
        b = dt.datetime.fromisoformat(ts_b)
        if a.tzinfo is None:
            a = a.replace(tzinfo=dt.UTC)
        if b.tzinfo is None:
            b = b.replace(tzinfo=dt.UTC)
        return max(0.0, round((b - a).total_seconds() / 3600.0, 2))
    except ValueError:
        return None


def get_systemic_latency_and_closing_stats(
    conn: sqlite3.Connection,
    *,
    region: str | None = None,
) -> dict[str, Any]:
    """Systemic staffing latency by stage & region + commercial closing conversion (R9: ZERO per-person tracking!)."""
    where = "WHERE region = ?" if region else ""
    params = [region.upper()] if region else []
    rows = conn.execute(
        f"SELECT region, created_at, ready_at, first_proposed_at, confirmed_at FROM staffing_requests {where}",
        params,
    ).fetchall()

    t_ready: list[float] = []
    t_prop: list[float] = []
    t_conf: list[float] = []
    by_reg: dict[str, list[float]] = {}

    for r in rows:
        h1 = _hours_between(r["created_at"], r["ready_at"])
        h2 = _hours_between(r["ready_at"], r["first_proposed_at"])
        h3 = _hours_between(r["first_proposed_at"], r["confirmed_at"])
        if h1 is not None:
            t_ready.append(h1)
        if h2 is not None:
            t_prop.append(h2)
        if h3 is not None:
            t_conf.append(h3)
        tot = _hours_between(r["created_at"], r["confirmed_at"])
        if tot is not None:
            by_reg.setdefault(str(r["region"] or "OTHER"), []).append(tot)

    def avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 1) if xs else 0.0

    stage_rows = conn.execute("SELECT commercial_stage, COUNT(*) AS cnt FROM projects GROUP BY commercial_stage").fetchall()
    stages = {str(r["commercial_stage"]): int(r["cnt"]) for r in stage_rows}
    won = stages.get("closed_won", 0) + stages.get("signed", 0) + stages.get("active", 0)
    lost = stages.get("closed_lost", 0) + stages.get("cancelled", 0)
    closing_rate = round((won / (won + lost)) * 100.0, 1) if (won + lost) > 0 else 100.0

    return {
        "region_filter": region.upper() if region else "ALL",
        "avg_hours_intake_to_ready": avg(t_ready),
        "avg_hours_ready_to_proposed": avg(t_prop),
        "avg_hours_proposed_to_confirmed": avg(t_conf),
        "avg_total_hours_by_region": {reg: avg(vals) for reg, vals in sorted(by_reg.items())},
        "commercial_stages": stages,
        "closing_conversion_pct": closing_rate,
        "governance_note": "Systemic stage & regional averages only (R9: individual Staffing Manager tracking is disabled).",
    }


def get_leadership_dashboard_snapshot(
    conn: sqlite3.Connection,
    *,
    month: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    target_month = month or _default_month()
    alerts = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM leadership_alerts ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, created_at DESC LIMIT 20"
        ).fetchall()
    ]
    return {
        "month": target_month,
        "staffing_kpis": get_contract_staffing_kpis(conn, month=target_month, region=region),
        "unfilled_demand": get_unfilled_demand(conn, month=target_month, region=region),
        "systemic_latency": get_systemic_latency_and_closing_stats(conn, region=region),
        "alerts": alerts,
    }
