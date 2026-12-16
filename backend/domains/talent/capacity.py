"""Deterministic calendar math and R2/R4/R5 talent capacity calculator (zero LLM calls).

Enforces:
- Working days strictly Mon-Fri (inclusive)
- Daily free FTE = max(0.0, 1.0 - SUM(confirmed/completed allocs) - SUM(time_off))
- Soft-hold (PROPOSED) collision detection (R5)
- War-room `exclusive_focus` blocking + weekly adhoc hours cap (R2/R4)
- Deterministic contiguous free-window extraction for Plan B1 relays (R6)
"""

from __future__ import annotations

import calendar
import datetime as dt
import sqlite3
from dataclasses import dataclass, field
from typing import Any

REGION_DEFAULT_TZ: dict[str, float] = {
    "EMEA": 1.0,
    "NA": -5.0,
    "APAC": 9.0,
    "LATAM": -3.0,
}


def parse_date(value: str | dt.date) -> dt.date:
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(value[:10])


def iter_working_days(start: dt.date, end: dt.date) -> list[dt.date]:
    if end < start:
        return []
    days: list[dt.date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += dt.timedelta(days=1)
    return days


def working_days_between(start: dt.date, end: dt.date) -> int:
    return len(iter_working_days(start, end))


def month_bounds(year: int, month: int) -> tuple[dt.date, dt.date]:
    last_day = calendar.monthrange(year, month)[1]
    return dt.date(year, month, 1), dt.date(year, month, last_day)


def timezone_overlap_hours(tz_a: float, tz_b: float) -> float:
    """Deterministic business-day overlap using a 10h flexible enterprise window (08:30-18:30).

    Yields:
    - Same timezone: 10.0h
    - NYC (-5) vs Paris (+1): 4.0h (>= 3h R6 cross-region threshold)
    - NYC (-5) vs London (0): 5.0h
    - Tokyo (+9) vs Paris (+1): 2.0h (< 3h -> excluded for EMEA cross-region)
    """
    return max(0.0, round(10.0 - abs(tz_a - tz_b), 2))


@dataclass
class FreeSegment:
    start_date: dt.date
    end_date: dt.date
    working_days: int
    min_free_fte: float


@dataclass
class ProposedCollision:
    alloc_id: str
    request_id: str
    project_id: str
    customer_name: str
    contract_value_usd: float | None
    start_date: str
    end_date: str
    allocated_fte: float


@dataclass
class PersonWindowAvailability:
    person_id: str
    start_date: dt.date
    end_date: dt.date
    total_working_days: int
    min_free_fte: float
    avg_free_fte: float
    max_booked_fte: float
    has_exclusive_focus_conflict: bool
    weekly_adhoc_hours: float
    concurrent_projects: int
    max_pto_fte: float = 0.0
    free_segments: list[FreeSegment] = field(default_factory=list)
    proposed_collisions: list[ProposedCollision] = field(default_factory=list)


def compute_person_window_availability(
    conn: sqlite3.Connection,
    person_id: str,
    start_date: dt.date | str,
    end_date: dt.date | str,
    *,
    min_fte_for_segments: float = 1.0,
    exclude_request_id: str | None = None,
) -> PersonWindowAvailability:
    start = parse_date(start_date)
    end = parse_date(end_date)
    wdays = iter_working_days(start, end)
    if not wdays:
        return PersonWindowAvailability(
            person_id=person_id,
            start_date=start,
            end_date=end,
            total_working_days=0,
            min_free_fte=0.0,
            avg_free_fte=0.0,
            max_booked_fte=0.0,
            has_exclusive_focus_conflict=False,
            weekly_adhoc_hours=0.0,
            concurrent_projects=0,
        )

    start_iso = start.isoformat()
    end_iso = end.isoformat()

    # Fetch overlapping allocations (confirmed/completed for hard capacity, proposed for R5 collision check)
    alloc_rows = conn.execute(
        """
        SELECT a.id, a.request_id, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours, a.status,
               sr.project_id, sr.exclusive_focus AS req_exclusive,
               p.customer_name, p.contract_value_usd, p.exclusive_focus AS proj_exclusive
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        JOIN projects p ON p.id = sr.project_id
        WHERE a.person_id = ?
          AND a.status IN ('confirmed', 'completed', 'proposed')
          AND a.start_date <= ?
          AND a.end_date >= ?
        """,
        (person_id, end_iso, start_iso),
    ).fetchall()

    pto_rows = conn.execute(
        """
        SELECT start_date, end_date, fte_unavailable
        FROM time_off
        WHERE person_id = ?
          AND start_date <= ?
          AND end_date >= ?
        """,
        (person_id, end_iso, start_iso),
    ).fetchall()

    daily_booked: dict[dt.date, float] = {d: 0.0 for d in wdays}
    daily_pto: dict[dt.date, float] = {d: 0.0 for d in wdays}
    has_exclusive = False
    active_projects: set[str] = set()
    collisions: list[ProposedCollision] = []

    for row in alloc_rows:
        if exclude_request_id and row["request_id"] == exclude_request_id:
            continue
        a_start = parse_date(row["start_date"])
        a_end = parse_date(row["end_date"])
        status = row["status"]
        if status == "proposed":
            collisions.append(
                ProposedCollision(
                    alloc_id=str(row["id"]),
                    request_id=str(row["request_id"]),
                    project_id=str(row["project_id"]),
                    customer_name=str(row["customer_name"]),
                    contract_value_usd=float(row["contract_value_usd"])
                    if row["contract_value_usd"] is not None
                    else None,
                    start_date=str(row["start_date"]),
                    end_date=str(row["end_date"]),
                    allocated_fte=float(row["allocated_fte"]),
                )
            )
            continue

        # Confirmed or completed -> deducts real capacity
        active_projects.add(str(row["project_id"]))
        if int(row["req_exclusive"] or 0) == 1 or int(row["proj_exclusive"] or 0) == 1:
            has_exclusive = True
        fte = float(row["allocated_fte"] or 0.0)
        for d in wdays:
            if a_start <= d <= a_end:
                daily_booked[d] += fte

    for row in pto_rows:
        p_start = parse_date(row["start_date"])
        p_end = parse_date(row["end_date"])
        unavail = float(row["fte_unavailable"] or 1.0)
        for d in wdays:
            if p_start <= d <= p_end:
                daily_pto[d] += unavail

    # Weekly ad-hoc hours around the request start date (Mon-Sun ISO week), excluding own request_id!
    week_monday = start - dt.timedelta(days=start.weekday())
    week_sunday = week_monday + dt.timedelta(days=6)
    if exclude_request_id:
        adhoc_row = conn.execute(
            """
            SELECT COALESCE(SUM(adhoc_hours), 0.0) AS hrs
            FROM allocations
            WHERE person_id = ?
              AND request_id != ?
              AND status IN ('confirmed', 'proposed')
              AND start_date <= ?
              AND end_date >= ?
            """,
            (person_id, exclude_request_id, week_sunday.isoformat(), week_monday.isoformat()),
        ).fetchone()
    else:
        adhoc_row = conn.execute(
            """
            SELECT COALESCE(SUM(adhoc_hours), 0.0) AS hrs
            FROM allocations
            WHERE person_id = ?
              AND status IN ('confirmed', 'proposed')
              AND start_date <= ?
              AND end_date >= ?
            """,
            (person_id, week_sunday.isoformat(), week_monday.isoformat()),
        ).fetchone()
    weekly_adhoc = float(adhoc_row["hrs"] if adhoc_row else 0.0)

    daily_free = {d: max(0.0, round(1.0 - daily_booked[d] - daily_pto[d], 4)) for d in wdays}
    min_free = min(daily_free.values())
    avg_free = round(sum(daily_free.values()) / len(wdays), 4)
    max_booked = round(max(daily_booked[d] + daily_pto[d] for d in wdays), 4)
    max_pto = round(max(daily_pto.values()), 4)

    # Extract contiguous free segments meeting `min_fte_for_segments`
    segments: list[FreeSegment] = []
    seg_days: list[dt.date] = []
    for d in wdays:
        if daily_free[d] + 1e-6 >= min_fte_for_segments:
            seg_days.append(d)
        else:
            if seg_days:
                segments.append(
                    FreeSegment(
                        start_date=seg_days[0],
                        end_date=seg_days[-1],
                        working_days=len(seg_days),
                        min_free_fte=min(daily_free[x] for x in seg_days),
                    )
                )
                seg_days = []
    if seg_days:
        segments.append(
            FreeSegment(
                start_date=seg_days[0],
                end_date=seg_days[-1],
                working_days=len(seg_days),
                min_free_fte=min(daily_free[x] for x in seg_days),
            )
        )

    return PersonWindowAvailability(
        person_id=person_id,
        start_date=start,
        end_date=end,
        total_working_days=len(wdays),
        min_free_fte=round(min_free, 2),
        avg_free_fte=round(avg_free, 2),
        max_booked_fte=round(max_booked, 2),
        has_exclusive_focus_conflict=has_exclusive,
        weekly_adhoc_hours=round(weekly_adhoc, 2),
        concurrent_projects=len(active_projects),
        max_pto_fte=round(max_pto, 2),
        free_segments=segments,
        proposed_collisions=collisions,
    )


def compute_prorated_fte_in_window(
    alloc_start: dt.date | str,
    alloc_end: dt.date | str,
    allocated_fte: float,
    window_start: dt.date | str,
    window_end: dt.date | str,
) -> float:
    """Exact prorated FTE: `allocated_fte * active_working_days / window_working_days` (R8)."""
    a_s, a_e = parse_date(alloc_start), parse_date(alloc_end)
    w_s, w_e = parse_date(window_start), parse_date(window_end)
    total_wd = working_days_between(w_s, w_e)
    if total_wd == 0:
        return 0.0
    ov_start = max(a_s, w_s)
    ov_end = min(a_e, w_e)
    if ov_end < ov_start:
        return 0.0
    active_wd = working_days_between(ov_start, ov_end)
    return round(allocated_fte * (active_wd / total_wd), 4)


def serialize_availability(av: PersonWindowAvailability) -> dict[str, Any]:
    return {
        "person_id": av.person_id,
        "min_free_fte": av.min_free_fte,
        "avg_free_fte": av.avg_free_fte,
        "max_booked_fte": av.max_booked_fte,
        "has_exclusive_focus_conflict": av.has_exclusive_focus_conflict,
        "weekly_adhoc_hours": av.weekly_adhoc_hours,
        "concurrent_projects": av.concurrent_projects,
        "free_segments": [
            {
                "start_date": s.start_date.isoformat(),
                "end_date": s.end_date.isoformat(),
                "working_days": s.working_days,
                "min_free_fte": s.min_free_fte,
            }
            for s in av.free_segments
        ],
        "proposed_collisions": [
            {
                "alloc_id": c.alloc_id,
                "request_id": c.request_id,
                "project_id": c.project_id,
                "customer_name": c.customer_name,
                "contract_value_usd": c.contract_value_usd,
                "start_date": c.start_date,
                "end_date": c.end_date,
                "allocated_fte": c.allocated_fte,
            }
            for c in av.proposed_collisions
        ],
    }
