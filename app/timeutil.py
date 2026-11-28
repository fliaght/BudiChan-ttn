"""Time helpers. In the database every time is UTC, with seconds, in ISO 8601 with a "Z" at the end.
Because all times have the same format, sorting the text also sorts by time.
The downstream API shows local time instead (see to_local_iso).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_FMT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(_FMT)


def now_iso() -> str:
    return to_iso(utcnow())


def parse_iso(value: str | None) -> datetime | None:
    """Read an ISO 8601 time. No time zone = UTC. Returns None if the text is not a valid time."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone(timedelta(hours=1))      # no time zone data on this machine: use German winter time


def to_local_iso(value: str | datetime, zone: tzinfo) -> str:
    """UTC -> local time with its offset, e.g. 2026-11-28T15:45:00+01:00 (+02:00 in summer)."""
    dt = parse_iso(value) if isinstance(value, str) else value
    return dt.astimezone(zone).isoformat(timespec="seconds")


def iso_days_ago(days: int) -> str:
    return to_iso(utcnow() - timedelta(days=days))
