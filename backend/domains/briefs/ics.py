"""RFC 5545 .ics calendar export & zero-OAuth Google Calendar quick-add URL builder."""

from __future__ import annotations

import datetime as dt
import urllib.parse


def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def build_ics_event(
    *,
    uid: str,
    title: str,
    description: str,
    start_iso: str,
    end_iso: str | None = None,
    duration_hours: float = 1.0,
    location: str = "Remote",
) -> str:
    """Build a valid RFC 5545 .ics file for a confirmed workshop, handover, or mission kickoff."""
    now_utc = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")

    if "T" in start_iso:
        start_dt = dt.datetime.fromisoformat(start_iso).astimezone(dt.UTC)
        end_dt = (
            dt.datetime.fromisoformat(end_iso).astimezone(dt.UTC)
            if end_iso and "T" in end_iso
            else start_dt + dt.timedelta(hours=max(0.5, duration_hours))
        )
        dtstart = f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%SZ')}"
        dtend = f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%SZ')}"
    else:
        s_day = dt.date.fromisoformat(start_iso[:10])
        e_day = (dt.date.fromisoformat(end_iso[:10]) if end_iso else s_day) + dt.timedelta(days=1)
        dtstart = f"DTSTART;VALUE=DATE:{s_day.strftime('%Y%m%d')}"
        dtend = f"DTEND;VALUE=DATE:{e_day.strftime('%Y%m%d')}"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Mistral Staffing//AI-Native Staffing Tool//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}@mistral-staffing.ai",
        f"DTSTAMP:{now_utc}",
        dtstart,
        dtend,
        f"SUMMARY:{_ics_escape(title)}",
        f"DESCRIPTION:{_ics_escape(description)}",
        f"LOCATION:{_ics_escape(location)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def build_google_calendar_url(
    *,
    title: str,
    description: str,
    start_iso: str,
    end_iso: str | None = None,
    duration_hours: float = 1.0,
    location: str = "Remote",
) -> str:
    if "T" in start_iso:
        start_dt = dt.datetime.fromisoformat(start_iso).astimezone(dt.UTC)
        end_dt = (
            dt.datetime.fromisoformat(end_iso).astimezone(dt.UTC)
            if end_iso and "T" in end_iso
            else start_dt + dt.timedelta(hours=max(0.5, duration_hours))
        )
        dates = f"{start_dt.strftime('%Y%m%dT%H%M%SZ')}/{end_dt.strftime('%Y%m%dT%H%M%SZ')}"
    else:
        s_day = dt.date.fromisoformat(start_iso[:10])
        e_day = (dt.date.fromisoformat(end_iso[:10]) if end_iso else s_day) + dt.timedelta(days=1)
        dates = f"{s_day.strftime('%Y%m%d')}/{e_day.strftime('%Y%m%d')}"

    params = urllib.parse.urlencode(
        {
            "action": "TEMPLATE",
            "text": title,
            "details": description,
            "location": location,
            "dates": dates,
        }
    )
    return f"https://calendar.google.com/calendar/render?{params}"
