"""Shared deterministic parsing, slug, and city/region normalization utilities."""

from __future__ import annotations

import datetime as dt
import re

CITY_TO_REGION: dict[str, str] = {
    "paris": "EMEA",
    "lyon": "EMEA",
    "london": "EMEA",
    "londres": "EMEA",
    "milan": "EMEA",
    "milano": "EMEA",
    "berlin": "EMEA",
    "munich": "EMEA",
    "basel": "EMEA",
    "bâle": "EMEA",
    "zurich": "EMEA",
    "amsterdam": "EMEA",
    "madrid": "EMEA",
    "dublin": "EMEA",
    "stockholm": "EMEA",
    "brussels": "EMEA",
    "new york": "NA",
    "nyc": "NA",
    "san francisco": "NA",
    "boston": "NA",
    "chicago": "NA",
    "toronto": "NA",
    "seattle": "NA",
    "austin": "NA",
    "tokyo": "APAC",
    "singapore": "APAC",
    "sydney": "APAC",
    "seoul": "APAC",
    "bengaluru": "APAC",
    "bangalore": "APAC",
    "sao paulo": "LATAM",
    "são paulo": "LATAM",
    "mexico city": "LATAM",
    "bogota": "LATAM",
    "buenos aires": "LATAM",
    "santiago": "LATAM",
}

CITY_ALIASES: dict[str, str] = {
    "münchen": "Munich",
    "munchen": "Munich",
    "londres": "London",
    "singapour": "Singapore",
    "milano": "Milan",
    "séoul": "Seoul",
    "sao paulo": "São Paulo",
    "são paulo": "São Paulo",
    "genève": "Geneva",
    "geneve": "Geneva",
    "zürich": "Zurich",
    "bruxelles": "Brussels",
    "francfort": "Frankfurt",
    "köln": "Cologne",
    "koln": "Cologne",
    "warszawa": "Warsaw",
    "varsovie": "Warsaw",
    "nyc": "New York",
    "new york city": "New York",
    "sf": "San Francisco",
    "bay area": "San Francisco",
    "cdmx": "Mexico City",
    "mexico": "Mexico City",
    "tokio": "Tokyo",
    "tóquio": "Tokyo",
    "pékin": "Beijing",
    "pekin": "Beijing",
    "bâle": "Basel",
    "bale": "Basel",
}


def normalize_city_name(raw_city: str | None) -> str | None:
    """Canonicalize localized/abbreviated city spellings (e.g. München -> Munich, Londres -> London)."""
    if not raw_city or not raw_city.strip():
        return None
    cleaned = raw_city.strip()
    return CITY_ALIASES.get(cleaned.lower(), cleaned)


def infer_region_from_city(city: str | None) -> str | None:
    if not city:
        return None
    return CITY_TO_REGION.get(city.strip().lower())


def parse_iso_date(val: str | None) -> dt.date | None:
    if not val:
        return None
    try:
        return dt.date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def normalize_slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")


def dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def parse_bool_str(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    return None


def parse_float_str(val: str | None) -> float | None:
    if val is None:
        return None
    cleaned = val.strip().replace(",", "").replace("$", "").replace("€", "").lower()
    if not cleaned:
        return None
    is_pct = cleaned.endswith("%")
    if is_pct:
        cleaned = cleaned[:-1].strip()
    multiplier = 1.0
    if cleaned.endswith("k"):
        multiplier = 1_000.0
        cleaned = cleaned[:-1].strip()
    elif cleaned.endswith("m"):
        multiplier = 1_000_000.0
        cleaned = cleaned[:-1].strip()
    try:
        num = float(cleaned) * multiplier
        return num / 100.0 if is_pct else num
    except ValueError:
        return None


def parse_int_str(val: str | None) -> int | None:
    f = parse_float_str(val)
    return round(f) if f is not None else None


def parse_csv_slugs(val: str | None) -> list[str]:
    if not val:
        return []
    cleaned = val.strip().strip("[]")
    parts = [p.strip().strip("'\"") for p in re.split(r"[,;]+", cleaned) if p.strip()]
    return [p for p in parts if p]
