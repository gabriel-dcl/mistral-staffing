"""Person-wide absence windows. A client-specific swap never writes time off."""

from __future__ import annotations

import datetime as dt
import itertools
import sqlite3
import uuid
from collections import defaultdict

from backend.domains.talent.capacity import parse_date

_ONE_DAY = dt.timedelta(days=1)


def absence_windows(targets: list[sqlite3.Row], cutover: dt.date) -> list[tuple[dt.date, dt.date]]:
    """Union the remaining segments, without extending PTO through a successor's relay."""
    windows: list[tuple[dt.date, dt.date]] = []
    for row in sorted(targets, key=lambda a: a["start_date"]):
        start, end = max(cutover, parse_date(row["start_date"])), parse_date(row["end_date"])
        if start > end:
            continue
        if windows and start - windows[-1][1] <= _ONE_DAY:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    return windows


def record_full_absence(
    conn: sqlite3.Connection, person_id: str, start: dt.date, end: dt.date, reason: str
) -> None:
    """Top up existing partial time off to one FTE, preserving earlier records and reasons."""
    changes: dict[dt.date, float] = defaultdict(float)
    changes[start] = 0.0
    changes[end + _ONE_DAY] = 0.0
    for row in conn.execute(
        """SELECT start_date, end_date, fte_unavailable FROM time_off
           WHERE person_id = ? AND start_date <= ? AND end_date >= ?""",
        (person_id, end.isoformat(), start.isoformat()),
    ):
        changes[max(start, parse_date(row["start_date"]))] += float(row["fte_unavailable"])
        changes[min(end, parse_date(row["end_date"])) + _ONE_DAY] -= float(row["fte_unavailable"])

    unavailable = 0.0
    boundaries = sorted(changes)
    for left, right in itertools.pairwise(boundaries):
        unavailable += changes[left]
        if unavailable < 1.0 - 1e-6:
            conn.execute(
                """INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (f"TO-{uuid.uuid4().hex[:6].upper()}", person_id, left.isoformat(),
                 (right - _ONE_DAY).isoformat(), min(1.0, 1.0 - unavailable), reason),
            )
